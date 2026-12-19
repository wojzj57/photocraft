use craft::behavior::PixelSize;
use craft::behavior::geometry::Homography;
use craft::behavior::kurbo::Point;
use craft::imaging::ui::transform_preview::{PreviewMask, PreviewPixels, PreviewTextures, StyledPreview};
use craft::ui::canvas::{PixelRect, RasterSource};
use craft::ui::primitives::Revision;

use super::begin::{Entry, selected_now};
use super::{Arc, Color32, Document, Follow, LayerContent, LayerId, OpenPreview, PhotocraftApp, Several, cancel, json};
use crate::state::FreeTransform;

/// The two halves of the same snapshot: display the document without the moving pixels only
/// once the texture to draw in their place is ready.
pub(crate) struct Prepared {
    doc: Arc<Document>,
    pixels: PreviewPixels,
    above: Option<Above>,
    several: Option<Several>,
    hidden: Vec<LayerId>,
    area: Option<photocraft_geom::Rect>,
    opacity: f32,
    styled: bool,
    clip: Option<super::clip::ClipPreview>,
    lifted_adjustments: Option<Box<LiftedAdjustments>>,
    /// [`super::OpenPreview::texture_rect`]: the area `pixels` cover when it is more than the frame.
    texture_rect: Option<photocraft_geom::Rect>,
    texture_frame: Option<craft::behavior::kurbo::Rect>,
    source_authorize: Option<crate::services::AutomationAuthorizeFn>,
}

impl Prepared {
    pub(super) fn with_authorization(mut self, authorize: Option<crate::services::AutomationAuthorizeFn>) -> Self {
        self.source_authorize = authorize;
        self
    }

    pub(super) fn several_frame(&self) -> Option<photocraft_geom::Rect> {
        self.several.as_ref().map(|s| s.frame)
    }

    pub(super) fn install(self, app: &mut PhotocraftApp, session: u64, revision: u64, selected: Option<Vec<LayerId>>) {
        app.transform_area = self.area.map(|area| super::OpenArea { doc: self.doc.id, key: super::preview_key(session), revision, area });
        let textures = PreviewTextures::new(&mut app.texture_serials, format!("transform-{session}"), self.pixels);
        let mut preview = match app.transform_preview.take().filter(|p| p.session == session) {
            Some(mut preview) => {
                preview.doc = self.doc;
                preview.textures = textures;
                preview.preparation = Preparation::Ready;
                preview
            }
            None => OpenPreview::new(session, self.doc, textures, app.ui.tool),
        };
        preview.opacity = self.opacity;
        preview.source_authorize = self.source_authorize;
        if let Some(frame) = self.texture_frame {
            if let Some(placed) = app.ui.transform.as_mut().and_then(|t| t.placed.as_mut()) {
                placed.frame = frame;
            } else {
                super::begin::frame_empty_box(app, frame);
                preview.texture_frame = Some(frame);
            }
        }
        preview.above = self.above;
        preview.several = self.several;
        preview.styled = self.styled.then(|| StyledPreview::new(format!("transform-{session}-styled")));
        preview.clip = self.clip;
        preview.lifted_adjustments = self.lifted_adjustments;
        preview.texture_rect = self.texture_rect;
        preview.follow = selected.map(|ids| Follow { revision, hidden: self.hidden, selected: Some(ids) });
        app.transform_preview = Some(preview);
    }
}

type PreviewResult = Result<Prepared, String>;

pub(super) enum Preparation {
    Pending(PendingPreview),
    Ready,
    Failed,
}

/// The session owns both its cancellation flag and its result. A result from a closed
/// box therefore cannot be installed in the next one, even on the same document and layer.
pub(super) struct PendingPreview {
    result: std::sync::mpsc::Receiver<PreviewResult>,
    inline: Option<Box<dyn FnOnce() + Send>>,
    cancel: craft::host::queue::Cancel,
    frame: u64,
    revision: u64,
}

impl PendingPreview {
    fn new(app: &PhotocraftApp, ctx: &egui::Context, revision: u64, prepare: impl FnOnce(&dyn Fn() -> bool) -> PreviewResult + Send + 'static) -> Self {
        let (tx, result) = std::sync::mpsc::sync_channel(1);
        let cancel = craft::host::queue::Cancel::new();
        let token = cancel.clone();
        let repaint = ctx.clone();
        let build: Box<dyn FnOnce() + Send> = Box::new(move || {
            if !token.is_cancelled() {
                let prepared = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| prepare(&|| token.is_cancelled())))
                    .unwrap_or_else(|_| Err("Free Transform preview failed".into()));
                let _ = tx.send(prepared);
                repaint.request_repaint();
            }
        });
        let inline = if app.session.cooperative_jobs() || cfg!(target_arch = "wasm32") {
            Some(build)
        } else {
            app.framework.host().jobs().spawn("transform-preview", build);
            None
        };
        ctx.request_repaint();
        Self { result, inline, cancel, revision, frame: ctx.cumulative_frame_nr() }
    }

    fn take(&mut self, ctx: &egui::Context, wait: bool) -> Option<PreviewResult> {
        let frame = ctx.cumulative_frame_nr();
        if !wait && self.frame == frame {
            return None;
        }
        self.frame = frame;
        if let Some(build) = self.inline.take() {
            build();
        }
        if wait {
            return Some(self.result.recv().unwrap_or_else(|_| Err("Free Transform preview stopped".into())));
        }
        match self.result.try_recv() {
            Ok(result) => Some(result),
            Err(std::sync::mpsc::TryRecvError::Empty) => None,
            Err(std::sync::mpsc::TryRecvError::Disconnected) => Some(Err("Free Transform preview stopped".into())),
        }
    }
}

impl Drop for PendingPreview {
    fn drop(&mut self) {
        self.cancel.cancel();
    }
}

/// Open the controls' session before its first gesture update. Commands that need their
/// prepared preview immediately use the same snapshot builder inline.
pub(super) fn open_preview(
    app: &mut PhotocraftApp,
    ctx: &egui::Context,
    entry: Entry,
    transform: FreeTransform,
    doc: Arc<Document>,
    prepare: impl FnOnce(&dyn Fn() -> bool) -> PreviewResult + Send + 'static,
) -> Result<(), String> {
    if entry == Entry::Controls {
        return open_pending_preview(app, ctx, transform, doc, prepare);
    }
    let revision = app.session.active().ok_or("no document")?.revision;
    let selected = if transform.target.is_none() || crate::frame_tool::frame_transform(&transform) { selected_now(app) } else { None };
    let session = transform.id;
    let prepared = prepare(&|| false)?;
    app.ui.transform = Some(transform);
    prepared.install(app, session, revision, selected);
    Ok(())
}

/// Open the box while its preview is prepared in the background. The Frame tool uses this only
/// for large or uncertain press-started transforms, so geometry and drag can respond before compositing.
pub(super) fn open_pending_preview(
    app: &mut PhotocraftApp,
    ctx: &egui::Context,
    transform: FreeTransform,
    doc: Arc<Document>,
    prepare: impl FnOnce(&dyn Fn() -> bool) -> PreviewResult + Send + 'static,
) -> Result<(), String> {
    let revision = app.session.active().ok_or("no document")?.revision;
    let selected = if transform.target.is_none() || crate::frame_tool::frame_transform(&transform) { selected_now(app) } else { None };
    let session = transform.id;
    let pending = PendingPreview::new(app, ctx, revision, prepare);
    let textures = PreviewTextures::new(
        &mut app.texture_serials,
        format!("transform-{session}-pending"),
        PreviewPixels::new(egui::ColorImage::new([1, 1], vec![Color32::TRANSPARENT]), [1.0, 1.0]),
    );
    let mut preview = OpenPreview::new(session, doc, textures, app.ui.tool);
    preview.preparation = Preparation::Pending(pending);
    preview.follow = selected.map(|ids| Follow { revision, hidden: Vec::new(), selected: Some(ids) });
    app.transform_preview = Some(preview);
    app.ui.transform = Some(transform);
    Ok(())
}

pub(crate) fn poll_preview(app: &mut PhotocraftApp, ctx: &egui::Context) {
    finish_preview(app, ctx, false);
}

/// Publish the prepared snapshot and its moving pixels together. An explicit switch to Warp
/// needs the original texels before it can replace them with their unwarped version.
pub(super) fn finish_preview(app: &mut PhotocraftApp, ctx: &egui::Context, wait: bool) {
    let Some(pv) = app.transform_preview.as_mut() else { return };
    let Preparation::Pending(pending) = &mut pv.preparation else { return };
    let Some(result) = pending.take(ctx, wait) else { return };
    let (revision, session) = (pending.revision, pv.session);
    let selected = pv.follow.as_mut().and_then(|f| f.selected.take());
    match result {
        Ok(prepared) => prepared.install(app, session, revision, selected),
        Err(error) => {
            pv.preparation = Preparation::Failed;
            if pv.committing.is_none() {
                cancel(app);
            }
            crate::notices::error(app, error);
        }
    }
}

fn check_cancel(canceled: &dyn Fn() -> bool) -> Result<(), String> {
    if canceled() { Err("Free Transform preview canceled".into()) } else { Ok(()) }
}

pub(super) enum LayerPreview {
    Frame,
    Cached,
    Unfiltered,
}

pub(super) fn prepare_layer(
    doc: &Arc<Document>,
    id: LayerId,
    b: photocraft_geom::Rect,
    max_side: usize,
    mode: LayerPreview,
    plan: AbovePlan,
    canceled: &dyn Fn() -> bool,
) -> Result<Prepared, String> {
    let frame_only = matches!(mode, LayerPreview::Frame);
    let layer = doc.layer(id).ok_or("no layer")?;
    // Preview document: the moving pixels removed (layer hidden, or the selection lifted out).
    let mut pd = (**doc).clone();
    let mut lifted = None;
    // Type, shapes and smart objects move whole, selection or not (#2630): only pixels are lifted.
    if let Some(sel) = doc.selection.clone().filter(|_| !photocraft_engine::transform_cmds::moves_whole(layer) && layer.surface().is_some()) {
        if let Some(surf) = pd.layer_mut(id).and_then(|l| l.surface_mut()) {
            let (l, rest) = photocraft_engine::transform_cmds::split_selected(surf, &sel).map_err(|e| e.to_string())?;
            *surf = rest;
            lifted = Some(l);
        }
    } else if let Some(l) = pd.layer_mut(id) {
        l.visible = false;
    }
    plan.hide_in(&mut pd.layers);
    // Keep the chosen source in the hidden moving layer, where follow_edits
    // gets the session's pixels. Its filter result may cover a different area.
    let unfiltered = if matches!(mode, LayerPreview::Unfiltered) {
        check_cancel(canceled)?;
        pd.layer_mut(id).and_then(|l| use_unfiltered_smart_pixels(doc, l))
    } else {
        None
    };
    let frame = unfiltered.filter(|r| !r.is_empty()).unwrap_or(b);
    // A layer moving whole in a clipping group previews with the group (#6700); the layers
    // clipped to a moving base are drawn over the box with it.
    let clip = (lifted.is_none() && !frame_only).then(|| super::clip::ClipPreview::of(doc, id, frame, max_side));
    check_cancel(canceled)?;
    if let Some(c) = &clip {
        c.hide_in(&mut pd);
    }
    // What the preview document changes: the moving layer and the covering layers it leaves
    // out, so the canvas redraws only there (`transform_tool::damage`), not the whole document.
    let canvas = doc.bounds();
    let area = std::iter::once(id)
        .chain(plan.ids.iter().copied())
        .chain(clip.iter().flat_map(|c| c.drawn()))
        .map(|l| doc.layer(l).map_or(Some(canvas), |l| photocraft_compose::change_bounds(l, canvas)))
        .try_fold(photocraft_geom::Rect::EMPTY, |r, b| {
            let b = b?;
            Some(if r.is_empty() {
                b
            } else if b.is_empty() {
                r
            } else {
                r.union(&b)
            })
        });
    let whole = lifted.is_none();
    let styled = whole && (photocraft_compose::effects::has_effects(layer) || clip.as_ref().is_some_and(super::clip::ClipPreview::grouped));
    check_cancel(canceled)?;
    let above = plan.image(max_side);
    check_cancel(canceled)?;
    // A paragraph's frame is its text box, but its letters can draw outside it (descenders,
    // accents): the image covers both, and the frame's transform carries that area (`texture_quad`).
    let texture = if matches!(layer.content, LayerContent::Text(_)) { b.union(&photocraft_engine::transform_cmds::content_frame(doc, layer)) } else { b };
    let bounds = if unfiltered.is_some() { frame } else { texture };
    if bounds.is_empty() {
        return Err("Could not transform: the layer is empty".into());
    }
    let source = if clip.as_ref().is_some_and(super::clip::ClipPreview::separate_masks) {
        MovingSource::ClipBase(&layer.content)
    } else {
        unfiltered.and_then(|_| pd.layer(id)).map_or(MovingSource::Current, |l| MovingSource::Unfiltered(&l.content))
    };
    let mut masks = AdjustmentMasks::default();
    if lifted.is_some() && !frame_only {
        masks.follow(doc, id, false);
    }
    let hold = masks.feather;
    let bare = styled && !clip.as_ref().is_some_and(super::clip::ClipPreview::carries_adjustments);
    let (image, uv) = moving_preview_image(doc, id, lifted.as_ref(), bounds, max_side, bare || hold, source);
    let (image, lifted_adjustments) = if hold && let Some(shown) = adjusted(doc, id, bounds, &image, None) {
        (shown, Some(Box::new(LiftedAdjustments { image, uv, bounds, masks })))
    } else {
        (image, None)
    };
    // Only an unfiltered smart object's source moves the texture off `texture`.
    let texture_frame =
        (bounds != texture).then(|| craft::behavior::kurbo::Rect::new(f64::from(bounds.x0), f64::from(bounds.y0), f64::from(bounds.x1), f64::from(bounds.y1)));
    Ok(Prepared {
        texture_frame,
        source_authorize: None,
        doc: if frame_only { doc.clone() } else { Arc::new(pd) },
        pixels: PreviewPixels::new(image, uv),
        above: (!frame_only).then(|| Above::from_plan(max_side, plan, above)),
        hidden: (whole && !frame_only).then_some(id).into_iter().collect(),
        area,
        styled: styled && !frame_only,
        opacity: layer.opacity * layer.fill_opacity,
        several: None,
        clip,
        lifted_adjustments,
        texture_rect: (texture != b).then_some(texture),
    })
}

pub(super) fn prepare_several(
    doc: &Document,
    ids: Vec<LayerId>,
    top: LayerId,
    b: photocraft_geom::Rect,
    session: u64,
    max_side: usize,
    canceled: &dyn Fn() -> bool,
) -> PreviewResult {
    use photocraft_engine::transform_cmds as tc;
    // `under`: the canvas under the box, without the moving pixels. `moving`: those pixels alone.
    let mut under = doc.clone();
    let mut lifted = Vec::new();
    let mut hidden = Vec::new();
    for &id in &ids {
        check_cancel(canceled)?;
        let Some(l) = doc.layer(id) else { continue };
        match (doc.selection.as_ref().filter(|_| !tc::moves_whole(l)), l.surface()) {
            (Some(sel), Some(surf)) => {
                let (part, rest) = tc::split_selected(surf, sel).map_err(|e| e.to_string())?;
                if let Some(s) = under.layer_mut(id).and_then(|l| l.surface_mut()) {
                    *s = rest;
                }
                lifted.push((id, part));
            }
            _ => {
                if let Some(l) = under.layer_mut(id) {
                    l.visible = false;
                }
                hidden.push(id);
            }
        }
    }

    check_cancel(canceled)?;
    let above = Above::new(doc, top, max_side);
    above.hide_in(&mut under.layers);
    // Opacity, fill, masks and styles are in the composite already.
    let mut several = Several { name: format!("transform-{session}"), max_side, moving: Several::shown(doc, &ids, &lifted), lifted, ids, frame: b, rect: b };
    check_cancel(canceled)?;
    if b.is_empty() {
        several.frame = Several::unfiltered_bounds(&several.moving, &several.ids);
        if several.frame.is_empty() {
            return Err("Could not transform: the layers are empty".into());
        }
    }
    let pixels = several.pixels();
    Ok(Prepared {
        texture_frame: None,
        source_authorize: None,
        doc: Arc::new(under),
        pixels,
        above: Some(above),
        hidden,
        area: None,
        styled: false,
        opacity: 1.0,
        several: Some(several),
        clip: None,
        lifted_adjustments: None,
        texture_rect: None,
    })
}

pub(super) fn prepare_lone(
    doc: &Document,
    surf: &photocraft_raster::Surface,
    target: &serde_json::Value,
    layer: LayerId,
    b: photocraft_geom::Rect,
    max_side: usize,
    canceled: &dyn Fn() -> bool,
) -> PreviewResult {
    use photocraft_engine::transform_cmds as tc;
    let whole;
    let sel = match &doc.selection {
        Some(s) => s,
        None => {
            let mut s = photocraft_raster::Surface::new(photocraft_color::PixelFormat::GRAY8);
            s.fill_rect(b, &[1.0]);
            whole = s;
            &whole
        }
    };
    let (lifted, rest) = tc::split_gray_selected(surf, sel).map_err(|e| e.to_string())?.ok_or("this channel can't be transformed")?;
    check_cancel(canceled)?;
    let mut pd = doc.clone();
    let tp = json!({ "target": target });
    if let Ok(Some(s)) = tc::lone_target_mut(&mut pd, Some(layer), &tp) {
        *s = rest;
    }
    Ok(Prepared {
        texture_frame: None,
        source_authorize: None,
        doc: Arc::new(pd),
        pixels: read_surface(&lifted, b, max_side),
        above: None,
        hidden: Vec::new(),
        area: None,
        styled: false,
        opacity: 0.6,
        several: None,
        clip: None,
        lifted_adjustments: None,
        texture_rect: None,
    })
}

/// How a source rectangle is read into texels: the integer factor `k` that brings its long side
/// within the GPU's texture limit, and the texel counts that follow. The pixels and a mask of the
/// same rectangle use one `Reduction`, so the mask has one value per texel.
struct Reduction {
    /// Source pixels wide and high.
    size: [usize; 2],
    /// Source pixels per texel along each axis.
    k: usize,
    /// Texels wide and high.
    texels: [usize; 2],
}

impl Reduction {
    /// `None` for an empty rectangle.
    fn of(b: photocraft_geom::Rect, max_side: usize) -> Option<Self> {
        let (w, h) = (b.width() as usize, b.height() as usize);
        if w == 0 || h == 0 {
            return None;
        }
        let k = w.max(h).div_ceil(max_side.max(1)).max(1);
        Some(Self { size: [w, h], k, texels: [w.div_ceil(k), h.div_ceil(k)] })
    }

    /// The uv extent of the texels that covers the source.
    fn uv(&self) -> [f32; 2] {
        [self.size[0] as f32 / (self.texels[0] * self.k) as f32, self.size[1] as f32 / (self.texels[1] * self.k) as f32]
    }
}

/// `out` in rows of `len` texels, each with its row index, in parallel on native targets.
fn par_rows<T: Send>(out: &mut [T], len: usize, row: impl Fn(usize, &mut [T]) + Sync) {
    #[cfg(not(target_arch = "wasm32"))]
    {
        use rayon::prelude::*;
        out.par_chunks_mut(len.max(1)).enumerate().for_each(|(i, o)| row(i, o));
    }
    #[cfg(target_arch = "wasm32")]
    for (i, o) in out.chunks_mut(len.max(1)).enumerate() {
        row(i, o);
    }
}

/// Reads `b` of `surf` as premultiplied texels, at full resolution when it fits in `max_side`
/// (else box-filtered down by the smallest integer factor that fits), with the uv extent of them
/// that covers `b`. The layer's masks are [`read_mask`]'s, applied with `PreviewPixels::masked`.
pub(crate) fn read_surface(surf: &photocraft_raster::Surface, b: photocraft_geom::Rect, max_side: usize) -> PreviewPixels {
    let Some(r) = Reduction::of(b, max_side) else {
        return PreviewPixels::new(egui::ColorImage::new([1, 1], vec![Color32::TRANSPARENT]), [1.0, 1.0]);
    };
    let (w, k, [tw, th]) = (r.size[0], r.k, r.texels);
    let mut px = vec![Color32::TRANSPARENT; tw * th];
    // Read several output rows at once, so a tile read guard covers a band instead of one row.
    // Limit staging to 16 source rows and 1 MiB per batch, unless one output row already needs more.
    let source_rows_per_batch = 16.min((1024 * 1024 / size_of::<[u8; 4]>()) / w);
    let output_rows_per_batch = (source_rows_per_batch / k).clamp(1, th);
    par_rows(&mut px, tw * output_rows_per_batch, |batch, out| {
        let first_row = batch * output_rows_per_batch * k;
        let rows = (out.len() / tw * k).min(r.size[1] - first_row);
        let y0 = b.y0 + first_row as i32;
        let y1 = y0 + rows as i32;
        let mut buf = vec![[0u8; 4]; w * rows];
        surf.read_rgba8_into(photocraft_geom::Rect::new(b.x0, y0, b.x1, y1), &mut buf);
        if k == 1 {
            for (o, p) in out.iter_mut().zip(&buf) {
                *o = if p[3] == 255 { Color32::from_rgb(p[0], p[1], p[2]) } else { Color32::from_rgba_unmultiplied(p[0], p[1], p[2], p[3]) };
            }
            return;
        }
        for (source_rows, output_row) in buf.chunks(w * k).zip(out.chunks_mut(tw)) {
            for (tx, o) in output_row.iter_mut().enumerate() {
                let (x0, x1) = (tx * k, ((tx + 1) * k).min(w));
                let mut acc = [0u32; 4];
                let mut n = 0u32;
                for row in source_rows.chunks_exact(w) {
                    for p in &row[x0..x1] {
                        let c = Color32::from_rgba_unmultiplied(p[0], p[1], p[2], p[3]);
                        for (a, v) in acc.iter_mut().zip(c.to_array()) {
                            *a += u32::from(v);
                        }
                        n += 1;
                    }
                }
                let n = n.max(1);
                let v = acc.map(|a| ((a + n / 2) / n) as u8);
                *o = Color32::from_rgba_premultiplied(v[0], v[1], v[2], v[3]);
            }
        }
    });
    PreviewPixels::new(egui::ColorImage::new([tw, th], px), r.uv())
}

/// The mask `surface` over `b` at the factor [`read_surface`] reads `b` with: one value per texel
/// (the mean of the source pixels it covers), 0 hiding and 255 showing, at `density`.
pub(crate) fn read_mask(surface: &photocraft_raster::Surface, b: photocraft_geom::Rect, max_side: usize, density: f32) -> PreviewMask {
    let Some(r) = Reduction::of(b, max_side) else { return PreviewMask::new(vec![255], density) };
    let (w, k, [tw, th]) = (r.size[0], r.k, r.texels);
    let channels = surface.channels().max(1);
    let mut values = vec![255u8; tw * th];
    par_rows(&mut values, tw, |ty, out| {
        let y0 = b.y0 + (ty * k) as i32;
        let y1 = (y0 + k as i32).min(b.y1);
        let rows = (y1 - y0).max(0) as usize;
        let read = surface.read_region(photocraft_geom::Rect::new(b.x0, y0, b.x1, y1));
        let at = |x: usize, row: usize| read.get((row * w + x) * channels).copied().unwrap_or(1.0);
        for (tx, o) in out.iter_mut().enumerate() {
            let (x0, x1) = (tx * k, ((tx + 1) * k).min(w));
            let (mut sum, mut n) = (0.0f32, 0u32);
            for row in 0..rows {
                for x in x0..x1 {
                    sum += at(x, row);
                    n += 1;
                }
            }
            *o = ((sum / n.max(1) as f32).clamp(0.0, 1.0) * 255.0).round() as u8;
        }
    });
    PreviewMask::new(values, density)
}

pub(super) fn has_rendered_smart_filters(smart: &photocraft_doc::SmartObject) -> bool {
    smart.filters_enabled && smart.smart_filters.iter().any(|filter| filter.visible)
}

/// Replace the smart-filter result only in the temporary layer drawn by Free Transform.
pub(super) fn use_unfiltered_smart_pixels(doc: &Document, layer: &mut photocraft_doc::Layer) -> Option<photocraft_geom::Rect> {
    let LayerContent::Smart(smart) = &mut layer.content else { return None };
    if !has_rendered_smart_filters(smart) {
        return None;
    }
    // A missing linked source can still have a usable cached image. Keep that cache if there
    // are no source pixels to preview, without changing the live document or its filter stack.
    let surface = photocraft_engine::smart_cmds::render_below_filter(doc, smart, 0).ok()??;
    let bounds = surface.content_bounds();
    smart.cache = Some(surface);
    smart.filters_enabled = false;
    smart.filter_mask = None;
    Some(bounds)
}

/// Texels of the moving pixels over `b`: full resolution unless the long side exceeds the GPU's
/// `max_side` (#91: this used to be capped at 2048 px, so big layers previewed blurry), plus the
/// uv extent covering `b`. `bare` leaves the layer's own style, opacity and fill out of a
/// flattened render: the styled preview applies them to the moved pixels itself.
pub(super) fn preview_image(
    doc: &Document,
    id: LayerId,
    lifted: Option<&photocraft_raster::Surface>,
    b: photocraft_geom::Rect,
    max_side: usize,
    bare: bool,
) -> (egui::ColorImage, [f32; 2]) {
    moving_preview_image(doc, id, lifted, b, max_side, bare, MovingSource::Current)
}

pub(super) enum MovingSource<'a> {
    Current,
    /// The clipping compositor applies stationary masks at the destination.
    ClipBase(&'a LayerContent),
    /// Both masks are resolved at the translated document position.
    Unmasked(&'a LayerContent),
    Unfiltered(&'a LayerContent),
    /// Use the original pixels with the current masks. The box or styled
    /// composite applies the current opacity and fill at draw time.
    Held(&'a LayerContent, Option<&'a photocraft_doc::BlendIf>),
}

pub(super) fn moving_preview_image(
    doc: &Document,
    id: LayerId,
    lifted: Option<&photocraft_raster::Surface>,
    b: photocraft_geom::Rect,
    max_side: usize,
    bare: bool,
    source: MovingSource<'_>,
) -> (egui::ColorImage, [f32; 2]) {
    let layer = doc.layer(id);
    let held = matches!(source, MovingSource::Held(..));
    // Reapply adjustments to the session's original raster, never to an
    // already adjusted texture or a solo render with its masks baked in.
    let content = match source {
        MovingSource::Current => layer.map(|l| &l.content),
        MovingSource::Held(content, _) | MovingSource::ClipBase(content) | MovingSource::Unmasked(content) => Some(content),
        MovingSource::Unfiltered(_) => None,
    };
    let raw = lifted.or(match content {
        Some(LayerContent::Raster(s)) => Some(s),
        _ => None,
    });
    // Groups and type/fill layers preview from a flattened render of just that layer.
    let rendered;
    let surf = match raw {
        Some(s) => s,
        None => {
            let mut solo = doc.clone();
            if layer.is_some() {
                solo_layer(&mut solo.layers, id);
            } else {
                // Keep the previous fallback for an invalid id: render the document, with only
                // top-level clipping disabled. Production callers get ids from this document.
                for l in &mut solo.layers {
                    l.clipped = false;
                }
            }
            if held {
                super::clip::show_with_ancestors(&mut solo, id);
            }
            if let Some(l) = solo.layer_mut(id) {
                if let MovingSource::Unfiltered(content) | MovingSource::Held(content, _) = source {
                    l.content = content.clone();
                }
                if bare {
                    l.effects.enabled = false;
                }
                if bare || held {
                    l.opacity = 1.0;
                    l.fill_opacity = 1.0;
                }
            }
            preserve_group_masks(doc, &mut solo, id, Some(b));
            let buf = photocraft_compose::render(&solo, b);
            let mut s = photocraft_raster::Surface::new(photocraft_color::PixelFormat::RGBA8);
            let flat: Vec<f32> = buf.px.iter().flat_map(|p| *p).collect();
            s.write_region(b, &flat);
            rendered = s;
            &rendered
        }
    };
    let pixels = read_surface(surf, b, max_side);
    // A flattened render already has the masks applied; linked masks move with the pixels of a
    // raster layer, so its moving texels carry them (#205).
    let moving_mask = layer.filter(|_| raw.is_some()).and_then(|l| {
        if matches!(source, MovingSource::Unmasked(_)) {
            return None;
        }
        if matches!(source, MovingSource::ClipBase(_)) && l.mask.as_ref().is_some_and(|m| m.enabled) && l.vector_mask.as_ref().is_some_and(|m| m.enabled) {
            let mut linked = l.clone();
            linked.mask = linked.mask.filter(|m| m.linked);
            linked.vector_mask = linked.vector_mask.filter(|v| v.linked);
            preview_mask(&linked, b, max_side)
        } else {
            preview_mask(l, b, max_side)
        }
    });
    let pixels = match moving_mask {
        Some(mask) => pixels.masked(&mask),
        None => pixels,
    };
    // The styled preview draws the style over the bare pixels, so the adjustments can't go under it.
    let ranges = match source {
        MovingSource::Held(_, ranges) => ranges,
        _ => None,
    };
    let image = if bare { pixels.image } else { adjusted(doc, id, b, &pixels.image, ranges).unwrap_or(pixels.image) };
    (image, pixels.base_uv)
}

/// The preview document holds only the pixels left behind. Keep the sampled
/// selection (including linked masks) at preview resolution, in the original
/// frame, so neither a box edit nor later painting changes its source.
pub(super) struct LiftedAdjustments {
    image: egui::ColorImage,
    uv: [f32; 2],
    bounds: photocraft_geom::Rect,
    masks: AdjustmentMasks,
}

impl LiftedAdjustments {
    pub(super) fn follow(&mut self, doc: &Document, id: LayerId) -> Option<PreviewPixels> {
        self.masks.follow(doc, id, false).then(|| {
            let shown = adjusted(doc, id, self.bounds, &self.image, None).unwrap_or_else(|| self.image.clone());
            PreviewPixels::new(shown, self.uv)
        })
    }
}

/// `image` (texels of `b`) with the adjustment layers over layer `id` applied, as the canvas
/// applies them to the layer (#11486): the moving pixels are drawn over the document under the
/// box, so the adjustments that stay in it would not reach them. Each adjustment's mask is read
/// where the texels were, before the box moved them. Documents other than RGB are left as they are.
pub(super) fn adjusted(
    doc: &Document,
    id: LayerId,
    b: photocraft_geom::Rect,
    image: &egui::ColorImage,
    ranges: Option<&photocraft_doc::BlendIf>,
) -> Option<egui::ColorImage> {
    let mut adjustments = Vec::new();
    adjustments_over(&doc.layers, id, doc, &mut Adjustments::Render(&mut adjustments));
    let [tw, th] = image.size;
    if adjustments.is_empty() || doc.mode != photocraft_color::ColorMode::Rgb || tw == 0 || th == 0 {
        return None;
    }
    let k = (b.width() as usize).div_ceil(tw).max((b.height() as usize).div_ceil(th)).max(1);
    let texels = photocraft_geom::Rect::new(0, 0, tw as i32, th as i32);
    let mut flat = photocraft_doc::Document::new("", photocraft_geom::Size { width: tw as u32, height: th as u32 }, doc.mode, doc.depth);
    flat.icc_profile = doc.icc_profile.clone();
    let mut moving = photocraft_doc::Layer::raster("", photocraft_color::PixelFormat::RGBA8);
    if let Some(ranges) = ranges {
        moving.blend_if.clone_from(ranges);
    }
    if let Some(s) = moving.surface_mut() {
        let px: Vec<f32> = image.pixels.iter().flat_map(|c| c.to_srgba_unmultiplied().map(|v| f32::from(v) / 255.0)).collect();
        s.write_region(texels, &px);
    }
    flat.layers.push(moving);
    let canvas = doc.bounds();
    for mut a in adjustments {
        at_texels(&mut a, canvas, b, k, [tw, th], doc.depth == photocraft_color::SampleType::U8 && b == canvas && texels == canvas);
        flat.layers.push(a);
    }
    let rgba = photocraft_compose::render(&flat, texels).to_rgba8();
    let px: Vec<Color32> = rgba.pixels.as_chunks::<4>().0.iter().map(|p| Color32::from_rgba_unmultiplied(p[0], p[1], p[2], p[3])).collect();
    if px.len() != tw * th {
        return None;
    }
    Some(egui::ColorImage::new([tw, th], px))
}

/// Whether [`adjusted`] changes the moving texels of layer `id`: an adjustment over it in an RGB
/// document.
pub(super) fn adjusts(doc: &Document, id: LayerId) -> bool {
    doc.mode == photocraft_color::ColorMode::Rgb && adjustments_over(&doc.layers, id, doc, &mut Adjustments::Present)
}

/// The adjustment program in compositing order. Each operation appears
/// once. A group's entry follows its children and identifies their start,
/// so nesting and reordering both affect the key.
#[derive(PartialEq)]
struct AdjustmentSource {
    id: LayerId,
    opacity: u32,
    excluded_channels: u32,
    vector: Option<photocraft_doc::VectorMask>,
    pixel: Option<(u64, u32, u32)>,
    step: AdjustmentStep,
}

#[derive(PartialEq)]
enum AdjustmentStep {
    Group {
        first: usize,
        special: bool,
        board: Option<photocraft_geom::Rect>,
    },
    Layer {
        operation: Box<photocraft_doc::Adjustment>,
        fill: u32,
        blend: photocraft_color::BlendMode,
        blend_if: photocraft_doc::BlendIf,
        advanced: photocraft_doc::AdvancedBlending,
    },
}

impl AdjustmentSource {
    fn new(layer: &photocraft_doc::Layer, step: AdjustmentStep) -> Self {
        Self {
            id: layer.id,
            opacity: layer.opacity.to_bits(),
            excluded_channels: layer.excluded_channels,
            vector: layer.vector_mask.as_ref().filter(|m| m.enabled).cloned(),
            pixel: layer.mask.as_ref().filter(|m| m.enabled).map(|m| (m.surface.generation(), m.density.to_bits(), m.feather.to_bits())),
            step,
        }
    }

    fn colour_only(&self) -> bool {
        match &self.step {
            AdjustmentStep::Layer { advanced, .. } => advanced.is_default(),
            AdjustmentStep::Group { board, .. } => board.is_none(),
        }
    }
}

#[derive(Default)]
pub(super) struct AdjustmentMasks {
    sources: Vec<AdjustmentSource>,
    // Special coverage starts tracking the moving image's adjustment
    // stack. A muted subtree may return, and other adjustments can still
    // contribute while it is absent.
    tracking: bool,
    // A lifted raster has no other copy of its moving pixels. Retain the
    // source also for a feather that can become eligible on the next edit.
    feather: bool,
}

impl AdjustmentMasks {
    /// The styled base can start with ordinary adjustments already above it.
    pub(super) fn track_stack(&mut self) {
        self.tracking = true;
    }

    pub(super) fn active(&self) -> bool {
        !self.sources.is_empty()
    }

    /// A mask on an adjustment samples document positions even when
    /// the clipping group has no other ink or colour conditions.
    pub(super) fn masked_adjustment(&self) -> bool {
        self.sources.iter().any(|s| matches!(s.step, AdjustmentStep::Layer { .. }) && (s.vector.is_some() || s.pixel.is_some()))
    }

    pub(super) fn tracking(&self) -> bool {
        self.tracking
    }

    pub(super) fn follow(&mut self, doc: &Document, id: LayerId, bare: bool) -> bool {
        let mut next = Self { tracking: self.tracking, ..Self::default() };
        if !bare && doc.mode == photocraft_color::ColorMode::Rgb && doc.depth == photocraft_color::SampleType::U8 {
            // Discover without copying parameters for ordinary previews.
            // Only on first activation do we revisit earlier operations,
            // including those before the group that started tracking.
            if !next.tracking {
                adjustments_over(&doc.layers, id, doc, &mut Adjustments::Masks { next: &mut next, record: false });
            }
            if next.tracking {
                adjustments_over(&doc.layers, id, doc, &mut Adjustments::Masks { next: &mut next, record: true });
            }
        }
        let changed = next.sources != self.sources;
        *self = next;
        changed
    }
}

/// Adjustments above an independently composited clipping group. Prepare
/// soft coverage once per edit. A hard vector can be evaluated just where
/// the styled frame samples it, without retaining a canvas-sized result.
pub(super) fn prepare_clip_masks(l: &mut photocraft_doc::Layer, canvas: photocraft_geom::Rect) {
    if !super::clip::defer_hard_mask(l, canvas) {
        if let Some(surface) = photocraft_compose::masks::combined_mask(l, canvas) {
            l.mask = Some(photocraft_doc::LayerMask { surface, ..photocraft_doc::LayerMask::reveal_all() });
        }
        l.vector_mask = None;
    }
    for child in l.children_mut().into_iter().flatten() {
        prepare_clip_masks(child, canvas);
    }
}

/// At fractional strength the compositor multiplies the group's coverage
/// before byte rounding. Keep a resolved soft vector at its original depth
/// when the preview uses precisely the document's pixel grid.
pub(super) fn soft_group(l: &photocraft_doc::Layer) -> bool {
    matches!(&l.content, LayerContent::Group(g) if g.artboard.is_none())
        && l.opacity > 0.
        && l.opacity < 1.
        && l.mask.is_none()
        && l.vector_mask.as_ref().is_some_and(|v| v.enabled && v.feather > 0.)
}

pub(super) fn after_clip(doc: &Document, id: LayerId) -> (Vec<photocraft_doc::Layer>, Vec<bool>) {
    let mut layers = Vec::new();
    adjustments_over(&doc.layers, id, doc, &mut Adjustments::Render(&mut layers));
    let original = layers
        .iter_mut()
        .map(|l| {
            let soft = soft_group(l);
            prepare_clip_masks(l, doc.bounds());
            soft && l.mask.as_ref().is_some_and(|m| m.surface.format() == photocraft_rgb8::masks::cache::FORMAT)
        })
        .collect();
    (layers, original)
}

/// Layer `l` (an adjustment, or a Pass Through group of them) and its children unclipped, with
/// their masks read at texel scale ([`texel_mask`]); an artboard's board becomes part of its mask.
fn at_texels(l: &mut photocraft_doc::Layer, canvas: photocraft_geom::Rect, b: photocraft_geom::Rect, k: usize, texels: [usize; 2], native: bool) {
    l.mask = texel_mask(l, canvas, b, k, texels, native);
    l.vector_mask = None;
    l.clipped = false;
    if let LayerContent::Group(g) = &mut l.content
        && let Some(board) = g.artboard.take().map(|ab| ab.rect)
    {
        let mask = l.mask.get_or_insert_with(photocraft_doc::LayerMask::reveal_all);
        let [tw, th] = texels;
        let r = photocraft_geom::Rect::new(0, 0, tw as i32, th as i32);
        let mut values = mask.surface.read_region(r);
        for (i, v) in values.iter_mut().enumerate() {
            let (x, y) = texel_centre(b, k, i % tw, i / tw);
            if !board.contains(x, y) {
                *v = 0.0;
            }
        }
        mask.surface.write_region(r, &values);
    }
    for c in l.children_mut().into_iter().flatten() {
        at_texels(c, canvas, b, k, texels, false);
    }
}

/// Layer `l`'s enabled masks (density and feather applied) at texel scale: one value
/// per texel of `b`, read at the centre of the source pixels the texel averages (those inside `b`).
/// `None` without a mask.
fn texel_mask(
    l: &photocraft_doc::Layer,
    canvas: photocraft_geom::Rect,
    b: photocraft_geom::Rect,
    k: usize,
    [tw, th]: [usize; 2],
    native: bool,
) -> Option<photocraft_doc::LayerMask> {
    let combined = photocraft_compose::masks::combined_mask(l, canvas);
    if native && soft_group(l) && combined.as_ref().is_some_and(|s| s.format() == photocraft_rgb8::masks::cache::FORMAT) {
        return combined.map(|surface| photocraft_doc::LayerMask { surface, ..photocraft_doc::LayerMask::reveal_all() });
    }
    let pixel = l.mask.as_ref().filter(|m| m.enabled);
    let (surface, density) = match (&combined, pixel) {
        (Some(s), _) => (s, 1.0),
        (None, Some(m)) => (&m.surface, m.density),
        (None, None) => return None,
    };
    let mut values = Vec::with_capacity(tw * th);
    for ty in 0..th {
        for tx in 0..tw {
            let (x, y) = texel_centre(b, k, tx, ty);
            values.push(1.0 - density * (1.0 - surface.sample_channel(x, y, 0)));
        }
    }
    let mut mask = photocraft_doc::LayerMask::reveal_all();
    mask.surface.write_region(photocraft_geom::Rect::new(0, 0, tw as i32, th as i32), &values);
    Some(mask)
}

/// The canvas pixel at the centre of the source pixels texel `(tx, ty)` of `b` averages (those
/// inside `b`) at reduction `k`.
fn texel_centre(b: photocraft_geom::Rect, k: usize, tx: usize, ty: usize) -> (i32, i32) {
    let centre = |t: usize, side: usize| (t * k + ((t + 1) * k).min(side).max(t * k + 1) - 1) / 2;
    (b.x0 + centre(tx, b.width() as usize) as i32, b.y0 + centre(ty, b.height() as usize) as i32)
}

/// Follow exactly the same stacks as the render, without cloning adjustment
/// layers or building mask surfaces when checking for edits.
enum Adjustments<'a> {
    Render(&'a mut Vec<photocraft_doc::Layer>),
    Masks { next: &'a mut AdjustmentMasks, record: bool },
    Present,
}

impl Adjustments<'_> {
    fn children(&mut self, layers: &[photocraft_doc::Layer], doc: &Document) -> bool {
        let mut found = false;
        for (j, c) in layers.iter().enumerate().filter(|(_, c)| c.visible && !c.clipped) {
            found |= self.include(c, &layers[j + 1..], doc);
        }
        found
    }

    fn include(&mut self, l: &photocraft_doc::Layer, above: &[photocraft_doc::Layer], doc: &Document) -> bool {
        match &l.content {
            LayerContent::Adjustment(operation) => {
                match self {
                    Self::Render(out) => out.push(l.clone()),
                    Self::Masks { next, record: true } if l.opacity != 0.0 || !l.advanced.is_default() => {
                        next.sources.push(AdjustmentSource::new(
                            l,
                            AdjustmentStep::Layer {
                                operation: Box::new(operation.clone()),
                                fill: l.fill_opacity.to_bits(),
                                blend: l.blend,
                                blend_if: l.blend_if.clone(),
                                advanced: l.advanced,
                            },
                        ));
                    }
                    _ => {}
                }
                true
            }
            LayerContent::Group(_) if !l.clipped => pass_through(l, above, doc, self),
            _ => false,
        }
    }
}

/// The visible adjustment layers over layer `id` in `layers` (bottom to top) that adjust it: the
/// ones clipped to it or to a group holding it, the unclipped ones over it in its stack and in every
/// stack holding it, and those in Pass Through groups there (kept in their groups, for the groups'
/// opacity and masks). Adjustments clipped to another layer adjust only that one.
fn adjustments_over(layers: &[photocraft_doc::Layer], id: LayerId, doc: &Document, out: &mut Adjustments<'_>) -> bool {
    let Some(at) = layers.iter().position(|l| contains(l, id)) else { return false };
    let mut found = false;
    if let Some(LayerContent::Group(g)) = layers.get(at).filter(|l| l.id != id).map(|l| &l.content) {
        found = adjustments_over(&g.children, id, doc, out);
    }
    // The layers clipped to the one holding `id` adjust it too.
    let mut clipped_to_it = true;
    for (i, l) in layers.iter().enumerate().skip(at + 1) {
        clipped_to_it &= l.clipped;
        if !l.visible || (l.clipped && !clipped_to_it) {
            continue;
        }
        found |= out.include(l, &layers[i + 1..], doc);
    }
    found
}

pub(super) fn feathered_group<'a>(doc: &Document, layer: &'a photocraft_doc::Layer) -> Option<photocraft_rgb8::masks::GroupFeather<'a>> {
    use photocraft_vector::feather;
    let native = doc.mode == photocraft_color::ColorMode::Rgb && doc.depth == photocraft_color::SampleType::U8;
    photocraft_rgb8::masks::GroupFeather::new(layer, doc.bounds(), native, feather::feather_sigma, feather::reach, feather::path_area)
}

/// Include only the adjustments group `l` applies to what is under it, with its opacity
/// and masks. Skip it when it holds none, or when the compositor renders it isolated: not Pass
/// Through, below full fill, with effects or Blend If, a frame, or holding an adjustment while a
/// visible layer is clipped to it (`photocraft_compose::composite`).
fn pass_through(l: &photocraft_doc::Layer, above: &[photocraft_doc::Layer], doc: &Document, out: &mut Adjustments<'_>) -> bool {
    let LayerContent::Group(g) = &l.content else { return false };
    let clipped_over = above.iter().take_while(|c| c.clipped).any(|c| c.visible);
    let holds_adjustment = g.children.iter().any(|c| c.visible && matches!(c.content, LayerContent::Adjustment(_)));
    if l.frame.is_some()
        || l.blend != photocraft_color::BlendMode::PassThrough
        || l.fill_opacity < 1.0
        || photocraft_compose::effects::has_effects(l)
        || (clipped_over && holds_adjustment)
        || photocraft_compose::blend_if_active(l, doc.mode)
    {
        return false;
    }
    // Select on the source group before dropping its siblings and settings.
    // Even a hidden clipped layer changes which coverage the canvas uses.
    let clipped = above.first().is_some_and(|c| c.clipped);
    let mut children = Vec::new();
    let out = match out {
        Adjustments::Present => return Adjustments::Present.children(&g.children, doc),
        Adjustments::Masks { next, record } => {
            let first = next.sources.len();
            let mut nested = Adjustments::Masks { next, record: *record };
            if !nested.children(&g.children, doc) {
                return false;
            }
            let feathered = feathered_group(doc, l).is_some();
            let special = feathered || photocraft_rgb8::rectangles::for_group(doc, l, clipped).is_some();
            // A fractional soft group can use resolved U16 coverage
            // from the first frame, before it has ever been full strength.
            next.tracking |= special || soft_group(l);
            next.feather |= feathered
                || (l.opacity != 1.0 && l.mask.is_none() && l.vector_mask.as_ref().is_some_and(|vm| vm.enabled && vm.feather == 1.0 && vm.density == 1.0));
            // Excluding all colour channels leaves alpha alone. Ignore a
            // muted run only when its adjustments cannot affect alpha.
            if next.sources.len() != first {
                let board = g.artboard.as_ref().map(|a| a.rect);
                if board.is_none()
                    && (l.opacity == 0.0 || photocraft_compose::channel_weights(l, doc.mode) == Some([0.; 3]))
                    && next.sources[first..].iter().all(AdjustmentSource::colour_only)
                {
                    next.sources.truncate(first);
                } else {
                    next.sources.push(AdjustmentSource::new(l, AdjustmentStep::Group { first, special, board }));
                }
            }
            return true;
        }
        Adjustments::Render(out) => out,
    };
    if !Adjustments::Render(&mut children).children(&g.children, doc) {
        return false;
    }
    use photocraft_vector::{CompiledVectorMask, feather};
    let coverage = photocraft_rgb8::rectangles::group_mask_in(doc, l, clipped, feather::path_area)
        .or_else(|| feathered_group(doc, l).map(|mask| mask.surface(CompiledVectorMask::new, CompiledVectorMask::render_sequential, feather::gaussian)));
    let mut group = photocraft_doc::Layer::group(l.name.clone(), children);
    group.opacity = l.opacity;
    group.excluded_channels = l.excluded_channels;
    // An artboard confines its adjustments to the board ([`at_texels`] folds it into the mask);
    // its background is a covering layer, not part of the adjustment.
    if let (LayerContent::Group(new), Some(ab)) = (&mut group.content, &g.artboard) {
        new.artboard = Some(photocraft_doc::Artboard { background: photocraft_doc::ArtboardBackground::Transparent, ..ab.clone() });
    }
    if let Some(surface) = coverage {
        group.mask = Some(photocraft_doc::LayerMask { surface, ..photocraft_doc::LayerMask::reveal_all() });
    } else {
        // Both projections inherit this vector unchanged. Its source id
        // lets the ordinary combined-mask cache reuse the same U16 tiles.
        // Special coverage above has already resolved its own context.
        if soft_group(l) {
            group.id = l.id;
        }
        group.mask.clone_from(&l.mask);
        group.vector_mask.clone_from(&l.vector_mask);
    }
    out.push(group);
    true
}

/// The layer's masks as the moving texels carry them: the enabled masks when all of them are linked
/// (the vector mask and feathering folded in as the compositor applies them), else the linked
/// pixel mask alone. `None` when no enabled mask moves with the pixels.
fn preview_mask(l: &photocraft_doc::Layer, b: photocraft_geom::Rect, max_side: usize) -> Option<PreviewMask> {
    let pixel = l.mask.as_ref().filter(|m| m.enabled);
    let vector = l.vector_mask.as_ref().filter(|v| v.enabled);
    let linked_pixel = pixel.filter(|m| m.linked);
    if pixel.is_none_or(|m| m.linked)
        && vector.is_none_or(|v| v.linked)
        && let Some(surface) = photocraft_compose::masks::combined_mask(l, b)
    {
        return Some(read_mask(&surface, b, max_side, 1.0));
    }
    linked_pixel.map(|m| read_mask(&m.surface, b, max_side, m.density))
}

/// The layers covering the moving one ([`covering`]), composited on their own and drawn over its
/// preview, so the layer keeps its place in the stack while the box is open (#2439): they cover
/// it, as in Photoshop, instead of the moving pixels covering the whole document. The canvas
/// under the box leaves them out ([`Above::hide_in`]). Built when the session starts and again
/// when an edit changes the document; the box itself moves without re-compositing.
pub(super) struct Above {
    pub(super) max_side: usize,
    /// The covering layers (whole layers or groups, at any depth).
    pub(super) ids: Vec<LayerId>,
    /// Their composite (premultiplied texels) and the canvas area it covers; `None` when nothing
    /// visible covers the layer.
    pub(super) shown: Option<(egui::ColorImage, photocraft_geom::Rect)>,
    /// Counts the composites made, for the raster display's texture cache.
    revision: u64,
}

/// What covers a layer ([`covering`]) and the document to composite it from: the cheap half of
/// [`Above`], so the composite ([`AbovePlan::image`]) can run off the UI thread.
pub(super) struct AbovePlan {
    pub(super) ids: Vec<LayerId>,
    up: Document,
    rect: photocraft_geom::Rect,
}

impl AbovePlan {
    pub(super) fn new(doc: &Document, id: LayerId) -> Self {
        let (mut ids, mut applied) = (Vec::new(), Vec::new());
        covering(&doc.layers, id, &mut ids, &mut applied);
        let mut up = doc.clone();
        let mut covers = doc.clone();
        show_only(&mut covers.layers, &ids);
        // Adjustment layers over the covering ones (`applied`) stay in the document under the box
        // as well, and are composited with the covering layers so those keep the adjustment.
        let keep: Vec<LayerId> = ids.iter().chain(&applied).copied().collect();
        show_only(&mut up.layers, &keep);
        let canvas = up.bounds();
        // An adjustment touches only pixels the covering layers have, so they alone bound the composite.
        let rect = covers
            .layers
            .iter()
            .filter(|l| l.visible)
            .fold(photocraft_geom::Rect::EMPTY, |r, l| r.union(&photocraft_compose::composite_bounds(l, canvas).unwrap_or(canvas)))
            .intersect(&canvas);
        Self { ids, up, rect }
    }

    /// How many canvas pixels the covering composite spans.
    pub(super) fn area(&self) -> u64 {
        self.rect.size().area()
    }

    /// The covering layers' composite (the heavy part; any thread). `None` when nothing covers.
    pub(super) fn image(&self, max_side: usize) -> Option<(egui::ColorImage, [f32; 2])> {
        (!self.rect.is_empty()).then(|| composite_image(&self.up, self.rect, max_side))
    }

    /// Leave the covering layers out of `layers` (the document under the box).
    pub(super) fn hide_in(&self, layers: &mut [photocraft_doc::Layer]) {
        hide_ids(&self.ids, layers);
    }
}

fn hide_ids(ids: &[LayerId], layers: &mut [photocraft_doc::Layer]) {
    for l in layers.iter_mut() {
        if ids.contains(&l.id) {
            l.visible = false;
        } else if let LayerContent::Group(g) = &mut l.content {
            hide_ids(ids, &mut g.children);
        }
    }
}

impl Above {
    // PLAN: `new` and `from_plan` lost their `ctx` and `name` arguments (the composite is a
    // `RasterSource`, not an uploaded texture); the callers in begin.rs (tools-w27) pass neither.
    pub(super) fn new(doc: &Document, id: LayerId, max_side: usize) -> Self {
        let plan = AbovePlan::new(doc, id);
        let image = plan.image(max_side);
        Self::from_plan(max_side, plan, image)
    }

    /// An `Above` from its plan and the composite made from it.
    pub(super) fn from_plan(max_side: usize, plan: AbovePlan, image: Option<(egui::ColorImage, [f32; 2])>) -> Self {
        Self { max_side, ids: plan.ids, shown: image.map(|(image, _)| (image, plan.rect)), revision: 0 }
    }

    /// Composite what covers layer `id` of `doc` (the live document) again.
    pub(super) fn rebuild(&mut self, doc: &Document, id: LayerId) {
        let plan = AbovePlan::new(doc, id);
        let image = plan.image(self.max_side);
        let revision = self.revision + 1;
        *self = Self::from_plan(self.max_side, plan, image);
        self.revision = revision;
    }

    /// Leave the covering layers out of `layers` (the document under the box).
    pub(super) fn hide_in(&self, layers: &mut [photocraft_doc::Layer]) {
        hide_ids(&self.ids, layers);
    }

    /// The map that places the composite's unit square on the canvas area it covers; `None` when
    /// nothing covers the layer.
    pub(super) fn frame(&self) -> Option<Homography> {
        let (_, r) = self.shown.as_ref()?;
        let at = |x: i32, y: i32| Point::new(f64::from(x), f64::from(y));
        Homography::unit_to_quad([at(r.x0, r.y0), at(r.x1, r.y0), at(r.x1, r.y1), at(r.x0, r.y1)])
    }
}

/// The composite as a raster source: the texels as they are, at the composite's own size (it can
/// be smaller than the area it covers when the area was reduced to fit the texture limit; the
/// display's [frame](Above::frame) scales it).
impl RasterSource for Above {
    fn size(&self) -> PixelSize {
        self.shown.as_ref().map_or(PixelSize::new(0, 0), |(image, _)| PixelSize::new(image.size[0] as u32, image.size[1] as u32))
    }

    fn revision(&self) -> Revision {
        Revision::new(self.revision)
    }

    fn damage(&self, since: Revision) -> Option<PixelRect> {
        // A new composite replaces every texel, so only an unchanged revision has no damage.
        (since == self.revision()).then(PixelRect::default)
    }

    fn read(&self, region: PixelRect, factor: u32, out: &mut egui::ColorImage) {
        let Some((image, _)) = &self.shown else { return };
        let factor = factor.max(1) as i64;
        let [width, height] = image.size;
        let [out_width, out_height] = out.size;
        for y in 0..out_height {
            for x in 0..out_width {
                let sx = i64::from(region.x0) + x as i64 * factor;
                let sy = i64::from(region.y0) + y as i64 * factor;
                let inside = sx >= 0 && sy >= 0 && (sx as usize) < width && (sy as usize) < height;
                let texel = if inside { image.pixels.get(sy as usize * width + sx as usize).copied() } else { None };
                if let Some(o) = out.pixels.get_mut(y * out_width + x) {
                    *o = texel.unwrap_or(Color32::TRANSPARENT);
                }
            }
        }
    }
}

/// `rect` of `doc`'s composite as premultiplied texels: full resolution when it fits in
/// `max_side`, composited in bands (no full-size float copy), else area-averaged down to fit.
pub(super) fn composite_image(doc: &Document, rect: photocraft_geom::Rect, max_side: usize) -> (egui::ColorImage, [f32; 2]) {
    let (w, h) = (rect.width() as usize, rect.height() as usize);
    let to_color = |p: &[u8; 4]| Color32::from_rgba_unmultiplied(p[0], p[1], p[2], p[3]);
    if w.max(h) <= max_side.max(1) {
        let mut px = Vec::with_capacity(w * h);
        let _ = photocraft_compose::render_bands(doc, rect, 0, |band| {
            px.extend(band.to_rgba8().pixels.as_chunks::<4>().0.iter().map(to_color));
            Ok::<(), ()>(())
        });
        px.resize(w * h, Color32::TRANSPARENT);
        return (egui::ColorImage::new([w, h], px), [1.0, 1.0]);
    }
    let k = w.max(h).div_ceil(max_side.max(1));
    let (tw, th) = (w.div_ceil(k).max(1), h.div_ceil(k).max(1));
    let buf = photocraft_compose::render_reduced_rect(doc, rect, tw as u32, th as u32);
    let px: Vec<Color32> = buf.to_rgba8().pixels.as_chunks::<4>().0.iter().map(to_color).collect();
    let [bw, bh] = [buf.rect.width() as usize, buf.rect.height() as usize];
    if px.len() != bw * bh || bw == 0 || bh == 0 {
        return (egui::ColorImage::new([1, 1], vec![Color32::TRANSPARENT]), [1.0, 1.0]);
    }
    (egui::ColorImage::new([bw, bh], px), [1.0, 1.0])
}

/// A layer that composites over anything the same as over transparency, so it can be drawn over
/// the moving pixels on its own: a Normal layer that isn't an adjustment, or a Normal or Pass
/// Through group of such layers (hidden layers count, they draw nothing). Adjustment layers and
/// the other blend modes depend on what is under them.
fn plain(l: &photocraft_doc::Layer) -> bool {
    use photocraft_color::BlendMode;
    !l.visible
        || match &l.content {
            LayerContent::Adjustment(_) => false,
            LayerContent::Group(g) => matches!(l.blend, BlendMode::Normal | BlendMode::PassThrough) && g.children.iter().all(plain),
            _ => l.blend == BlendMode::Normal,
        }
}

/// The layers over `id` in `layers` (bottom to top, groups holding `id` searched too) that cover
/// it in the preview, into `out`: every [`plain`] one, from the top down. A layer that isn't plain
/// (an adjustment, a blend mode) is passed over and stays in the document under the box: it can't
/// be drawn on its own, so the plain layers under it no longer wait for it to cover the moving
/// layer (#9387). An adjustment layer over covering layers goes to `applied`: it stays under the
/// box and is composited with them as well, so they keep its adjustment. A clipping group goes as
/// a whole, and the layers clipped to `id` (or to the group holding it) stay with it.
pub(super) fn covering(layers: &[photocraft_doc::Layer], id: LayerId, out: &mut Vec<LayerId>, applied: &mut Vec<LayerId>) {
    // Adjustments met since the last covering layer: they count once one lies under them.
    let mut pending: Vec<LayerId> = Vec::new();
    let mut end = layers.len();
    while end > 0 {
        // The clipping group ending at `end`: its base and the layers clipped to it.
        let mut start = end - 1;
        while start > 0 && layers.get(start).is_some_and(|l| l.clipped) {
            start -= 1;
        }
        let unit = layers.get(start..end).unwrap_or_default();
        if unit.iter().any(|l| contains(l, id)) {
            // A group holding `id` with nothing clipped to it: go on inside it.
            if let [g] = unit
                && g.id != id
                && let LayerContent::Group(group) = &g.content
                && matches!(g.blend, photocraft_color::BlendMode::Normal | photocraft_color::BlendMode::PassThrough)
            {
                let before = out.len();
                covering(&group.children, id, out, applied);
                if out.len() > before {
                    applied.append(&mut pending);
                }
            }
            return;
        }
        if unit.iter().all(plain) {
            out.extend(unit.iter().map(|l| l.id));
            if unit.iter().any(|l| l.visible) {
                applied.append(&mut pending);
            }
        } else if let [l] = unit
            && l.visible
            && matches!(l.content, LayerContent::Adjustment(_))
        {
            pending.push(l.id);
        }
        end = start;
    }
}

/// Hide everything in `layers` but the `keep` layers and the groups holding them.
pub(super) fn show_only(layers: &mut [photocraft_doc::Layer], keep: &[LayerId]) {
    for l in layers.iter_mut() {
        if keep.contains(&l.id) {
            continue;
        }
        match &mut l.content {
            LayerContent::Group(g) if g.children.iter().any(|c| keep.iter().any(|k| contains(c, *k))) => {
                // This ancestor only clips the covering children. Its background is already
                // on the base canvas; drawing it again would cover the moving layer in white.
                if let Some(board) = &mut g.artboard {
                    board.background = photocraft_doc::ArtboardBackground::Transparent;
                }
                show_only(&mut g.children, keep);
            }
            _ => l.visible = false,
        }
    }
}

/// Detaching a group can enable exterior samples. Rendering a still base
/// as Normal can disable them. Bake the source coverage only when it changes.
/// Only single-layer previews also isolate hard rectangles over a local area.
pub(super) fn preserve_group_masks(doc: &Document, solo: &mut Document, id: LayerId, hard_area: Option<photocraft_geom::Rect>) {
    use photocraft_rgb8::rectangles::{clipped_above, for_group};
    use photocraft_vector::{CompiledVectorMask, feather};
    let Some(path) = doc.path_of(id) else { return };
    for n in 1..=path.len() {
        let Some(source) = doc.layer_at(&path[..n]).filter(|l| l.is_group() && l.vector_mask.is_some()) else { continue };
        let Some(copy) = solo.layer_at_mut(&path[..n]) else { continue };
        let detached = source.clipped != copy.clipped || source.opacity != copy.opacity || source.fill_opacity != copy.fill_opacity;
        if !detached && source.blend == copy.blend && source.blend_if == copy.blend_if {
            continue;
        }
        let surface = if let Some(area) = hard_area
            && detached
            && clipped_above(doc, source).is_some_and(|clipped| for_group(doc, copy, clipped).is_some())
        {
            photocraft_compose::masks::combined_mask(source, area)
        } else {
            match (feathered_group(doc, source), feathered_group(doc, copy)) {
                (Some(mask), None) => Some(mask.surface(CompiledVectorMask::new, CompiledVectorMask::render_sequential, feather::gaussian)),
                (None, Some(_)) => photocraft_compose::masks::combined_mask(source, doc.bounds()),
                _ => None,
            }
        };
        if let Some(surface) = surface {
            copy.mask = Some(photocraft_doc::LayerMask { surface, ..photocraft_doc::LayerMask::reveal_all() });
            copy.vector_mask = None;
        }
    }
}

/// Leave only `id`, its descendants and the groups holding it visible. Every layer on that path
/// is detached from its clipping base because the base is hidden in this isolated render (#5239).
/// Hide every layer but `id` and the groups holding it, and unclip those, so a render shows that
/// layer alone (the Free Transform preview, Liquify's one-layer backdrop).
pub(crate) fn solo_layer(layers: &mut [photocraft_doc::Layer], id: LayerId) {
    for l in layers {
        if l.id == id {
            l.clipped = false;
            continue;
        }
        match &mut l.content {
            LayerContent::Group(g) if g.children.iter().any(|c| contains(c, id)) => {
                l.clipped = false;
                // Isolate the child, not the artboard's paper. Keep the board for clipping.
                if let Some(board) = &mut g.artboard {
                    board.background = photocraft_doc::ArtboardBackground::Transparent;
                }
                solo_layer(&mut g.children, id);
            }
            _ => l.visible = false,
        }
    }
}

pub(super) fn contains(l: &photocraft_doc::Layer, id: LayerId) -> bool {
    l.id == id || matches!(&l.content, LayerContent::Group(g) if g.children.iter().any(|c| contains(c, id)))
}
