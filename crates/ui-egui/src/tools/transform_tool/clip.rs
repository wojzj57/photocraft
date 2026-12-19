//! Clipping masks in the Free Transform live preview (#6700).
//!
//! The box draws the moving layer on its own, over the document without it. A layer clipped to a
//! base that stays would show whole, and the layers clipped to a moving base would vanish with
//! the base hidden under the box. So a layer in a clipping group is composited through the styled
//! preview's hook ([`StyledSource`]), rebuilt whenever the box or the layers change and drawn from
//! its cache otherwise, as the commit will draw it: a moving clipped layer shows only through its
//! base's pixels, and a moving base carries the layers clipped to it, which stay in place and show
//! through it where it now is.
//!
//! Like the styled preview, the composite is drawn over the canvas with Normal blending: the
//! moving layer's blend mode shows against the layers under it only after the commit.
//! Likewise a moving clipped layer is drawn over its base, which stays in the document under the
//! box, rather than inside it: exact where the base is opaque, while where the base is partly
//! transparent the base and what is under it show through a little more than after the commit.

use craft::imaging::ui::transform_preview::{PreviewPixels, PreviewTextures, StylePlan, StyledContent, StyledFrame, StyledSource};
use egui::ColorImage;
use photocraft_color::{BlendMode, ColorMode, PixelFormat};
use photocraft_compose::effects;
use photocraft_doc::{BlendIf, Document, FillCache, Layer, LayerContent, LayerId, LayerMask, VectorMask};
use photocraft_geom::Rect;
use photocraft_geom::warp::Warp;
use photocraft_raster::Surface;

use super::preview::{AdjustmentMasks, composite_image, feathered_group, solo_layer};
use crate::PhotocraftApp;
use crate::transform_fx;

/// The clipping group of a layer that moves whole, kept up to date with edits made while the box
/// is open ([`Self::follow`]).
pub(crate) struct ClipPreview {
    group: Option<Group>,
    /// The group's members and how they looked when `group` rendered them.
    key: Option<(Members, Vec<Look>)>,
    masks: GroupMasks,
    /// Special group masks applied by adjustments above the moving layer.
    adjustments: AdjustmentMasks,
    /// This Layer ranges already applied to the held raster before its adjustments.
    pub(super) base_ranges: Option<BlendIf>,
    base_masks: MovingMasks,
    /// Adjustments to apply to the sampled and clipped result, in stack order.
    after: Option<StyledStack>,
    mesh_base: Option<Box<MeshBase>>,
    max_side: usize,
    /// The rectangle the moving texels cover, to prepare them again ([`Self::frame`]).
    frame: Rect,
}

/// The clipping group a moving layer previews with.
enum Group {
    /// The moving layer is clipped to `base`, which stays: `shape` is the base's pixels.
    Clipped { base: LayerId, shape: Rendered },
    /// The moving layer is a clipping base: the layers clipped to it, from the bottom up, with
    /// their pixels. An adjustment layer has none of its own: its masks' coverage, `None` without
    /// a mask.
    Base { clipped: Vec<(LayerId, Option<Rendered>)> },
}

/// Which layers a clipping group holds besides the moving one.
#[derive(PartialEq)]
enum Members {
    /// Clipped to this base.
    Clipped(LayerId),
    /// The base of these, from the bottom up.
    Base(Vec<LayerId>),
}

/// What a member's prepared pixels hold of it: an edit to any of these renders them again.
#[derive(PartialEq)]
struct Look {
    content: LayerContent,
    mask: Option<LayerMask>,
    vector_mask: Option<VectorMask>,
    /// The base's live strength can also change its prepared mask.
    feathered: bool,
    blend_if: BlendIf,
    fill_cache: Option<FillCache>,
}

/// A layer rendered on its own: its pixels with its masks, without its style, opacity, fill or
/// blend mode (the work layer applies those live). Premultiplied texels over `rect`, of which
/// `uv` covers it, reduced like the moving texels when the layer is larger than a texture.
pub(crate) struct Rendered {
    rect: Rect,
    image: ColorImage,
    uv: [f32; 2],
}

impl ClipPreview {
    /// The clipping group the layer `id` of `doc` moves in, when it moves whole; its texels cover
    /// `frame`.
    pub(super) fn of(doc: &Document, id: LayerId, frame: Rect, max_side: usize) -> Self {
        let group = Group::of(doc, id, max_side);
        let mut result = Self {
            group,
            key: key(doc, id),
            masks: group_masks(doc, id, false),
            adjustments: AdjustmentMasks::default(),
            base_ranges: None,
            base_masks: MovingMasks::default(),
            after: None,
            mesh_base: None,
            max_side,
            frame,
        };
        result.follow_adjustments(doc, id);
        result
    }

    pub(super) fn mesh_texture(&self) -> Option<&PreviewTextures> {
        self.mesh_base.as_ref().and_then(|m| m.texture.as_ref())
    }

    pub(super) fn styled_quad(&self) -> bool {
        self.mesh_base.as_ref().is_some_and(|m| m.texture.is_none())
    }

    /// The rectangle the moving texels cover and their largest side.
    pub(super) fn frame(&self) -> (Rect, usize) {
        (self.frame, self.max_side)
    }

    /// Whether the moving layer is in a clipping group: the preview composites it.
    pub(super) fn grouped(&self) -> bool {
        self.group.is_some()
    }

    pub(super) fn carries_adjustments(&self) -> bool {
        self.after.is_none() && self.adjustments.active()
    }

    pub(super) fn separate_masks(&self) -> bool {
        self.base_masks.stationary
    }

    /// Follows an edit made while the box is open: the moving layer `id` clipped, released or
    /// given other layers clipped to it in `doc`, or a layer of its group given other pixels or
    /// masks, renders its group again. Report changes to its own group
    /// coverage separately from adjustments baked even into raw rasters.
    pub(super) fn follow(&mut self, doc: &Document, id: LayerId) -> (bool, bool) {
        let now = key(doc, id);
        let masks = group_masks(doc, id, self.masks.strengths.is_some());
        let coverage_changed = masks.rectangles != self.masks.rectangles || masks.feathers != self.masks.feathers;
        // A still base and its members share the moving layer's ancestors.
        // Rendered::of strips ancestor opacity and fill, but keeps their masks.
        if now != self.key || (coverage_changed && now.is_some()) {
            self.group = Group::of(doc, id, self.max_side);
            self.key = now;
        }
        let changed = coverage_changed || masks.strengths != self.masks.strengths;
        self.masks = masks;
        (changed, self.follow_adjustments(doc, id))
    }

    fn follow_adjustments(&mut self, doc: &Document, id: LayerId) -> bool {
        let layer = doc.layer(id);
        let plain = self.group.as_ref().filter(|group| group.plain_base(doc, id));
        let independent = plain.is_some_and(|group| group.independent(doc));
        // A hidden member or an empty ordinary raster contributes nothing
        // in compose_group. The base can still carry its adjustments, even
        // when one temporarily stops contributing and then returns.
        let empty = self.group.as_ref().is_some_and(|group| group.empty_over_base(doc));
        // Rebuilding linked coverage must not strip adjustments from the
        // held raster. An empty run still leaves those to the moving image
        // when a covering layer prevents an independent composite.
        let masked_empty = plain.is_some() && empty && layer.is_some_and(|l| is_masked(l) && l.blend_if.is_default());
        if (independent || masked_empty) && !self.adjustments.tracking() && super::preview::adjusts(doc, id) {
            self.adjustments.track_stack();
        }
        let base = layer.filter(|l| matches!(l.content, LayerContent::Raster(_)) && self.adjustments.tracking() && (empty || independent));
        let ranges = base.filter(|l| l.blend_if.ranges.iter().any(|[this, _]| !this.is_full()));
        let keep = base.is_some()
            && ranges.is_none_or(|l| {
                l.blend == BlendMode::Normal
                    && l.advanced.is_default()
                    && l.excluded_channels == 0
                    && l.blend_if.ranges.iter().all(|[_, under]| under.is_full())
            });
        let bare = (self.grouped() && !keep) || layer.is_some_and(effects::has_effects);
        let adjustments_changed = self.adjustments.follow(doc, id, bare);
        // This Layer must see the sampled base colour. A visible member
        // must also receive the adjustments over the entire clipping run.
        let was_after = self.after.is_some();
        let stationary =
            layer.is_some_and(|l| l.mask.as_ref().is_some_and(|m| m.enabled && !m.linked) || l.vector_mask.as_ref().is_some_and(|m| m.enabled && !m.linked));
        let after = independent && (stationary || self.adjustments.masked_adjustment() || (self.adjustments.tracking() && (!empty || ranges.is_some())));
        if !after {
            self.after = None;
        } else if !was_after || adjustments_changed {
            self.after = Some(StyledStack::new(doc, id));
        }
        let conditioned = ranges.filter(|_| self.carries_adjustments());
        // A covering layer can change which adjustments we draw here. It
        // cannot change which masks move with the base. Keep tracking the
        // linked subset even after the last stationary mask rejoins it.
        let masks = layer
            .filter(|_| plain.is_some() || conditioned.is_some())
            .map(|l| MovingMasks::of(l, plain.is_some() && stationary && conditioned.is_none()))
            .unwrap_or_default();
        let masks_changed = self.base_masks != masks;
        self.base_masks = masks;
        let applied = conditioned.map(|l| &l.blend_if);
        let ranges_changed = applied != self.base_ranges.as_ref();
        if ranges_changed {
            self.base_ranges = applied.cloned();
        }
        was_after != after || (!after && adjustments_changed) || ranges_changed || masks_changed
    }

    /// The pixels preparing this preview renders for the layer `id` of `doc`, so a large group
    /// prepares in the background with the rest.
    pub(super) fn area(doc: &Document, id: LayerId) -> u64 {
        let canvas = doc.bounds();
        // Whether the layers are a still base's shape rather than layers clipped to a moving base.
        let (ids, shape) = match members(doc, id) {
            Some(Members::Clipped(base)) => (vec![base], true),
            Some(Members::Base(ids)) => (ids, false),
            None => (Vec::new(), false),
        };
        ids.iter()
            .filter_map(|l| doc.layer(*l))
            .map(|l| {
                if is_adjustment(l) {
                    // Rendered over the whole canvas for its masks' coverage; with no mask, a
                    // clipped one is not rendered at all.
                    return if shape || is_masked(l) { canvas.size().area() } else { 0 };
                }
                photocraft_compose::composite_bounds(l, canvas).unwrap_or(canvas).intersect(&canvas).size().area()
            })
            .fold(0, u64::saturating_add)
    }

    /// Hide in `doc` (the document under the box) the layers this preview draws over the box.
    pub(super) fn hide_in(&self, doc: &mut Document) {
        for id in self.drawn() {
            if let Some(l) = doc.layer_mut(id) {
                l.visible = false;
            }
        }
    }

    /// The layers drawn over the box besides the moving one.
    pub(super) fn drawn(&self) -> impl Iterator<Item = LayerId> + '_ {
        let ids: &[(LayerId, Option<Rendered>)] = match &self.group {
            Some(Group::Base { clipped }) => clipped,
            _ => &[],
        };
        ids.iter().map(|(id, _)| *id)
    }
}

/// Linked masks already applied to the held raster by preview_mask.
/// They can change independently of the layer's opacity and ranges.
#[derive(Default, PartialEq)]
struct MovingMasks {
    stationary: bool,
    pixel: Option<(u64, u32, u32)>,
    vector: Option<VectorMask>,
}

impl MovingMasks {
    fn of(layer: &Layer, stationary: bool) -> Self {
        let pixel = layer.mask.as_ref().filter(|m| m.enabled);
        let vector = layer.vector_mask.as_ref().filter(|v| v.enabled);
        let combined = stationary || (pixel.is_none_or(|m| m.linked) && vector.is_none_or(|v| v.linked));
        Self {
            stationary,
            pixel: pixel.filter(|m| m.linked).map(|m| (m.surface.generation(), m.density.to_bits(), if combined { m.feather.to_bits() } else { 0 })),
            vector: vector.filter(|v| combined && v.linked).cloned(),
        }
    }
}

#[derive(Default)]
struct GroupMasks {
    /// Groups using rectangular coverage before preview isolation.
    rectangles: Vec<LayerId>,
    /// Soft masks baked into the original moving layer or its ancestors.
    feathers: Vec<(LayerId, VectorMask)>,
    /// Non-unit ancestor opacity and fill baked into a flattened moving texture.
    /// Keep tracking them even after the last mask loses eligibility.
    strengths: Option<Vec<(LayerId, u32, u32)>>,
}

fn group_masks(doc: &Document, id: LayerId, track_strengths: bool) -> GroupMasks {
    let mut masks = GroupMasks::default();
    let Some(path) = doc.path_of(id) else { return masks };
    let mut strengths = Vec::new();
    let mut layers = &doc.layers[..];
    for i in path {
        let Some(layer) = layers.get(i) else { break };
        // Even a hidden member of a clipping run changes mask coverage.
        let clipped = layers.get(i + 1).is_some_and(|l| l.clipped);
        if photocraft_rgb8::rectangles::for_group(doc, layer, clipped).is_some() {
            masks.rectangles.push(layer.id);
        } else if let Some(vm) = &layer.vector_mask
            && feathered_group(doc, layer).is_some()
        {
            masks.feathers.push((layer.id, vm.clone()));
        }
        if layer.id == id {
            // Raster texels come straight from the surface. The moving layer's
            // own opacity and fill are applied live, outside the texture.
            if (track_strengths || !masks.rectangles.is_empty() || !masks.feathers.is_empty()) && !matches!(layer.content, LayerContent::Raster(_)) {
                masks.strengths = Some(strengths);
            }
            break;
        }
        if layer.opacity != 1.0 || layer.fill_opacity != 1.0 {
            strengths.push((layer.id, layer.opacity.to_bits(), layer.fill_opacity.to_bits()));
        }
        let Some(children) = layer.children() else { break };
        layers = children;
    }
    masks
}

/// The layers in the clipping group of the layer `id` of `doc`: `None` for a layer in none.
fn members(doc: &Document, id: LayerId) -> Option<Members> {
    let path = doc.path_of(id)?;
    let (k, parent) = path.split_last()?;
    let siblings: &[Layer] = if parent.is_empty() {
        &doc.layers
    } else {
        match &doc.layer_at(parent)?.content {
            LayerContent::Group(g) => &g.children,
            _ => return None,
        }
    };
    if siblings.get(*k)?.clipped {
        return Some(Members::Clipped(siblings.get(..*k)?.iter().rev().find(|l| !l.clipped)?.id));
    }
    let clipped: Vec<_> = siblings.get(k + 1..)?.iter().take_while(|l| l.clipped).map(|l| l.id).collect();
    (!clipped.is_empty()).then_some(Members::Base(clipped))
}

/// The members of the layer `id`'s clipping group in `doc` and how they look.
fn key(doc: &Document, id: LayerId) -> Option<(Members, Vec<Look>)> {
    let members = members(doc, id)?;
    let ids = match &members {
        Members::Clipped(base) => std::slice::from_ref(base),
        Members::Base(ids) => ids.as_slice(),
    };
    let looks = ids
        .iter()
        .filter_map(|l| doc.layer(*l))
        .map(|l| Look {
            content: l.content.clone(),
            mask: l.mask.clone(),
            vector_mask: l.vector_mask.clone(),
            feathered: feathered_group(doc, l).is_some(),
            blend_if: l.blend_if.clone(),
            fill_cache: l.fill_cache.clone(),
        })
        .collect();
    Some((members, looks))
}

/// Shows the layer `id` of `doc` and the groups it is in, so it renders while any is hidden.
pub(super) fn show_with_ancestors(doc: &mut Document, id: LayerId) {
    let Some(path) = doc.path_of(id) else { return };
    for n in 1..=path.len() {
        if let Some(l) = doc.layer_at_mut(&path[..n]) {
            l.visible = true;
        }
    }
}

fn is_adjustment(layer: &Layer) -> bool {
    matches!(layer.content, LayerContent::Adjustment(_))
}

fn is_masked(layer: &Layer) -> bool {
    layer.mask.as_ref().is_some_and(|m| m.enabled) || layer.vector_mask.as_ref().is_some_and(|v| v.enabled)
}

impl Group {
    fn plain(l: &Layer) -> bool {
        matches!(l.content, LayerContent::Raster(_))
            && l.blend == BlendMode::Normal
            && l.advanced.is_default()
            && l.excluded_channels == 0
            && !effects::has_effects(l)
            && l.blend_if.ranges.iter().all(|[_, under]| under.is_full())
    }

    // Only the base determines which of its masks follow its pixels.
    // A change to a clipping member cannot take over that coverage.
    fn plain_base(&self, doc: &Document, id: LayerId) -> bool {
        let Self::Base { .. } = self else { return false };
        doc.mode == ColorMode::Rgb && doc.depth == photocraft_color::SampleType::U8 && doc.layers.first().is_some_and(|l| l.id == id && Self::plain(l))
    }

    /// A plain clipping group can include the upper adjustments in its
    /// own composite only when nothing else draws over the group.
    fn independent(&self, doc: &Document) -> bool {
        fn adjustment(l: &Layer) -> bool {
            !l.visible
                || (!l.clipped
                    && !effects::has_effects(l)
                    && l.advanced.is_default()
                    && match &l.content {
                        LayerContent::Adjustment(_) => true,
                        LayerContent::Group(g) => {
                            g.artboard.is_none()
                                && l.frame.is_none()
                                && l.blend == BlendMode::PassThrough
                                && l.fill_opacity == 1.0
                                && l.blend_if.is_default()
                                && g.children.iter().all(adjustment)
                        }
                        _ => false,
                    })
        }
        let Self::Base { clipped } = self else { return false };
        clipped.iter().all(|(id, _)| doc.layer(*id).is_some_and(|l| !l.visible || Self::plain(l))) && doc.layers.iter().skip(1 + clipped.len()).all(adjustment)
    }

    fn empty_over_base(&self, doc: &Document) -> bool {
        let Self::Base { clipped } = self else { return false };
        clipped.iter().all(|(id, pixels)| {
            doc.layer(*id).is_some_and(|l| {
                !l.visible
                    || (matches!(l.content, LayerContent::Raster(_))
                        && l.blend == BlendMode::Normal
                        && !effects::has_effects(l)
                        && pixels.as_ref().is_some_and(|p| p.rect.is_empty()))
            })
        })
    }

    fn of(doc: &Document, id: LayerId, max_side: usize) -> Option<Self> {
        Some(match members(doc, id)? {
            Members::Clipped(base) => {
                // An adjustment base has no pixels: what is clipped to it shows where its masks do.
                let prep = if doc.layer(base).is_some_and(is_adjustment) { Prep::Coverage } else { Prep::Shape };
                Self::Clipped { base, shape: Rendered::of(doc, base, max_side, prep)? }
            }
            Members::Base(ids) => Self::Base {
                clipped: ids
                    .into_iter()
                    .map(|l| {
                        let layer = doc.layer(l);
                        let adjustment = layer.is_some_and(is_adjustment);
                        let masked = layer.is_some_and(is_masked);
                        let prep = if adjustment { Prep::Coverage } else { Prep::Member };
                        (l, (!adjustment || masked).then(|| Rendered::of(doc, l, max_side, prep)).flatten())
                    })
                    .collect(),
            },
        })
    }
}

/// What a layer is rendered for.
#[derive(Clone, Copy, PartialEq)]
enum Prep {
    /// The shape of a still base: its pixels after its Blend If.
    Shape,
    /// A layer clipped to a moving base: the group applies its Blend If live.
    Member,
    /// An adjustment clipped to a moving base: its masks' coverage.
    Coverage,
}

impl Rendered {
    /// Composited at most `max_side` on a side, in bands or reduced: a large layer never takes a
    /// full-size float copy. [`Prep::Coverage`] renders white in place of the layer's content, so
    /// the alpha is its masks' coverage: an adjustment layer's, which has no pixels of its own.
    /// The groups it is in add their masks but not their opacity, fill or style, which the moving
    /// layer is drawn without too and which the cache key does not follow.
    fn of(doc: &Document, id: LayerId, max_side: usize, prep: Prep) -> Option<Self> {
        let coverage = prep == Prep::Coverage;
        let layer = doc.layer(id)?;
        let canvas = doc.bounds();
        // An adjustment has no bounds of its own: it covers the canvas where its masks let it.
        let bounds = if coverage { None } else { photocraft_compose::composite_bounds(layer, canvas) };
        let rect = bounds.unwrap_or(canvas).intersect(&canvas);
        if rect.is_empty() {
            return Some(Self { rect, image: ColorImage::new([1, 1], vec![egui::Color32::TRANSPARENT]), uv: [1.0, 1.0] });
        }
        let mut solo = doc.clone();
        solo_layer(&mut solo.layers, id);
        show_with_ancestors(&mut solo, id);
        if let Some(path) = solo.path_of(id) {
            for n in 1..path.len() {
                if let Some(g) = solo.layer_at_mut(&path[..n]) {
                    g.opacity = 1.0;
                    g.fill_opacity = 1.0;
                    g.effects.enabled = false;
                }
            }
        }
        let l = solo.layer_mut(id)?;
        l.effects.enabled = false;
        l.opacity = 1.0;
        l.fill_opacity = 1.0;
        l.blend = BlendMode::Normal;
        if coverage {
            l.content = LayerContent::Raster(Surface::with_default(PixelFormat::RGBA8, &[1.0; 4]));
        }
        if prep != Prep::Shape {
            // The group applies the member's Blend If live, and for an adjustment it judges the
            // result, not the placeholder.
            l.blend_if = Default::default();
        }
        super::preview::preserve_group_masks(doc, &mut solo, id, Some(rect));
        let (image, uv) = composite_image(&solo, rect, max_side);
        Some(Self { rect, image, uv })
    }

    /// The straight `[r, g, b, a]` at the document point `(x, y)`, transparent outside.
    fn at(&self, x: f64, y: f64) -> [f32; 4] {
        let r = self.rect;
        let (w, h) = (f64::from(r.width()), f64::from(r.height()));
        let (u, v) = ((x - f64::from(r.x0)) / w, (y - f64::from(r.y0)) / h);
        if !(0.0..1.0).contains(&u) || !(0.0..1.0).contains(&v) {
            return [0.0; 4];
        }
        let [iw, ih] = self.image.size;
        let tx = ((u * f64::from(self.uv[0]) * iw as f64) as usize).min(iw.saturating_sub(1));
        let ty = ((v * f64::from(self.uv[1]) * ih as f64) as usize).min(ih.saturating_sub(1));
        self.image.pixels.get(ty * iw + tx).map_or([0.0; 4], |c| c.to_srgba_unmultiplied().map(|v| f32::from(v) / 255.0))
    }

    /// These pixels over the work rectangle `area` at `scale` work pixels per document pixel, as
    /// a layer's surface in `format`: RGBA, or one channel for their alpha (a mask).
    fn work_surface(&self, area: Rect, scale: f64, format: PixelFormat) -> Surface {
        let mut s = Surface::new(format);
        let r = self.rect;
        let edge = |v: i32, up: bool| {
            let v = f64::from(v) * scale;
            (if up { v.ceil() } else { v.floor() }) as i32
        };
        let area = area.intersect(&Rect::new(edge(r.x0, false), edge(r.y0, false), edge(r.x1, true), edge(r.y1, true)));
        if area.is_empty() {
            return s;
        }
        let alpha = format.channels() == 1;
        let mut flat = Vec::with_capacity(area.width() as usize * area.height() as usize * format.channels());
        for y in area.y0..area.y1 {
            for x in area.x0..area.x1 {
                let p = self.at((f64::from(x) + 0.5) / scale, (f64::from(y) + 0.5) / scale);
                flat.extend(if alpha { &p[3..] } else { &p[..] });
            }
        }
        s.write_region(area, &flat);
        s
    }
}

/// The adjustment descriptors and the style budget change with edits,
/// not with the box's position.
struct StyledStack {
    layers: Vec<Layer>,
    /// Parallel to layers. A resolved group mask can keep its original tiles on the same grid.
    original: Vec<bool>,
    cost: f64,
}

impl StyledStack {
    fn new(doc: &Document, id: LayerId) -> Self {
        fn cost(l: &Layer) -> f64 {
            transform_fx::pixel_cost_ns(l) + l.children().into_iter().flatten().map(cost).sum::<f64>()
        }
        let (layers, original) = super::preview::after_clip(doc, id);
        Self { cost: layers.iter().map(cost).sum(), layers, original }
    }
}

/// The open session's moving layer in its clipping group, as the framework's styled preview
/// composites it.
pub struct ClipSource<'a> {
    /// The document as it is now: the layers' opacity, fill, style and visibility, so edits made
    /// while the box is open show.
    doc: &'a Document,
    layer: &'a Layer,
    clip: &'a Group,
    base_tested: bool,
    in_place: bool,
    stationary: bool,
    after: Option<&'a StyledStack>,
    revision: u64,
}

impl<'a> ClipSource<'a> {
    /// The source of the open session's moving layer. `None` for a layer in no clipping group or
    /// a hidden one.
    pub fn new(app: &'a PhotocraftApp) -> Option<Self> {
        let (t, pv) = (app.ui.transform.as_ref()?, app.transform_preview.as_ref()?);
        let preview = pv.clip.as_ref()?;
        let clip = preview.group.as_ref()?;
        let st = app.session.active().filter(|st| st.doc.id == pv.doc.id)?;
        let layer = st.doc.layer(LayerId(t.layer)).filter(|l| l.visible)?;
        Some(Self {
            doc: &st.doc,
            layer,
            clip,
            base_tested: preview.base_ranges.is_some(),
            in_place: t.untouched() && preview.frame == st.doc.bounds(),
            stationary: preview.separate_masks(),
            after: preview.after.as_ref(),
            revision: transform_fx::revision_of(st.revision, layer),
        })
    }

    /// The still layers of the group as they are now.
    fn clipped(&self) -> impl Iterator<Item = (&'a Layer, Option<&'a Rendered>)> + '_ {
        let ids: &'a [(LayerId, Option<Rendered>)] = match self.clip {
            Group::Base { clipped } => clipped,
            Group::Clipped { .. } => &[],
        };
        ids.iter().filter_map(|(id, px)| Some((self.doc.layer(*id)?, px.as_ref())))
    }
}

impl StyledSource for ClipSource<'_> {
    fn revision(&self) -> u64 {
        self.revision
    }

    fn pixel_cost_ns(&self) -> f64 {
        // The clip itself is one lookup per pixel; each clipped layer is composited again.
        self.clipped().fold(transform_fx::pixel_cost_ns(self.layer) + 4.0, |c, (l, _)| c + transform_fx::pixel_cost_ns(l)) + self.after.map_or(0.0, |a| a.cost)
    }

    fn reach(&self, scale: f64) -> i32 {
        // What is clipped stays inside the base: only the moving layer's own style reaches out.
        effects::margin(&transform_fx::work_layer(self.layer, scale))
    }

    fn compose(&self, plan: &StylePlan, content: &StyledContent) -> Option<ColorImage> {
        let work = transform_fx::work_layer(self.layer, plan.scale);
        match self.clip {
            Group::Clipped { base, shape } => {
                let mut buf = transform_fx::compose(self.doc, &work, plan, content)?;
                // The base shows its clipped layers at its opacity and fill; hidden, it hides them.
                let opacity = self.doc.layer(*base).map_or(0.0, |b| if b.visible { b.opacity * b.fill_opacity } else { 0.0 });
                let (s, w) = (plan.scale, buf.rect.width().max(1) as usize);
                let (x0, y0) = (buf.rect.x0, buf.rect.y0);
                for (i, p) in buf.px.iter_mut().enumerate() {
                    let (x, y) = (x0 + (i % w) as i32, y0 + (i / w) as i32);
                    p[3] *= shape.at((f64::from(x) + 0.5) / s, (f64::from(y) + 0.5) / s)[3] * opacity;
                }
                Some(transform_fx::image(&buf))
            }
            Group::Base { .. } => self.compose_group(work, plan, content),
        }
    }
}

impl ClipSource<'_> {
    /// The moving base (`work`, with `content` as its pixels) and the layers clipped to it,
    /// composited at `plan.scale` over `plan.shown` by the compositor that draws the document.
    fn compose_group(&self, mut work: Layer, plan: &StylePlan, content: &StyledContent) -> Option<ColorImage> {
        let area = Rect::new(content.rect.x0, content.rect.y0, content.rect.x1, content.rect.y1);
        if content.texels.len() != area.width() as usize * area.height() as usize {
            return None;
        }
        let flat: Vec<f32> = content.texels.iter().flat_map(|p| *p).collect();
        if let Some(s) = work.surface_mut() {
            s.write_region(area, &flat);
        }
        let shown = Rect::new(plan.shown.x0, plan.shown.y0, plan.shown.x1, plan.shown.y1);
        Some(self.draw_group(work, area, shown, plan.scale, None))
    }

    fn draw_group(&self, mut work: Layer, area: Rect, shown: Rect, s: f64, mesh: Option<(&Warp, f64)>) -> ColorImage {
        work.clipped = false;
        if self.base_tested {
            // The texels already carry the result. Testing the adjusted
            // colours again would change coverage (and double a fade).
            work.blend_if = BlendIf::default();
        }
        let sample = |x: i32, y: i32| {
            let (u, v) = (f64::from(x) + 0.5, f64::from(y) + 0.5);
            let (x, y) = match mesh {
                Some((w, sy)) => w.map(w.bounds[0] + u / s, w.bounds[1] + v / sy),
                None => (u / s, v / s),
            };
            (x.floor() as i32, y.floor() as i32)
        };
        if self.stationary {
            // Only linked masks have travelled with the sampled texels.
            work.mask = self.layer.mask.as_ref().filter(|m| m.enabled && !m.linked).cloned();
            work.vector_mask = self.layer.vector_mask.as_ref().filter(|m| m.enabled && !m.linked).cloned();
            super::preview::prepare_clip_masks(&mut work, self.doc.bounds());
            at_destination(&mut work, shown, self.doc.bounds(), &sample);
        }
        let mut layers = vec![work];
        for (l, px) in self.clipped() {
            let mut c = l.clone();
            c.clipped = true;
            // The prepared pixels carry the masks; an adjustment's carry only its masks' coverage.
            c.mask = None;
            c.vector_mask = None;
            c.fill_cache = None;
            match px {
                Some(px) if matches!(c.content, LayerContent::Adjustment(_)) => {
                    c.mask = Some(LayerMask { surface: px.work_surface(area, s, PixelFormat::GRAY8), ..LayerMask::reveal_all() });
                }
                Some(px) => c.content = LayerContent::Raster(px.work_surface(area, s, PixelFormat::RGBA8)),
                None => {}
            }
            photocraft_engine::image_cmds::scale_effects_preview(&mut c.effects, s as f32);
            c.effects.reference = c.effects.reference.map(|(x, y)| (x * s, y * s));
            layers.push(c);
        }
        let same_grid = self.in_place && mesh.is_none() && s == 1. && shown == self.doc.bounds();
        for (mut adjustment, original) in self.after.into_iter().flat_map(|a| a.layers.iter().cloned().zip(&a.original)) {
            if same_grid && *original {
                // The group's U16 tiles already address this grid. Child
                // masks still follow their usual sampling rules.
                for child in adjustment.children_mut().into_iter().flatten() {
                    at_destination(child, shown, self.doc.bounds(), &sample);
                }
            } else {
                at_destination(&mut adjustment, shown, self.doc.bounds(), &sample);
            }
            layers.push(adjustment);
        }
        let size = photocraft_geom::Size::new(shown.x1.max(1) as u32, shown.y1.max(1) as u32);
        // At the document's depth: 32-bit documents blend in linear light.
        let mut group = Document::new("", size, ColorMode::Rgb, self.doc.depth);
        group.global_light = self.doc.global_light;
        group.patterns = self.doc.patterns.clone();
        group.layers = layers.into();
        transform_fx::image(&photocraft_compose::render(&group, shown))
    }
}

/// A mesh has no styled pass. Compose the held base for its UVs, sampling
/// stationary masks at the document positions those UVs map to. Keep the
/// box's unconditioned texture intact across mode changes and undo.
struct MeshBase {
    revision: u64,
    warp: Warp,
    dragging: bool,
    // None reuses the box's destination sampler while the mesh is
    // still the exact translation or scale that opened Warp.
    texture: Option<PreviewTextures>,
}

fn follows_box(t: &super::FreeTransform, warp: &Warp) -> bool {
    let [a, b, c, d] = t.quad_array();
    a[1] == b[1]
        && b[0] == c[0]
        && c[1] == d[1]
        && d[0] == a[0]
        && c[0] > a[0]
        && c[1] > a[1]
        && !warp.is_identity()
        && *warp == super::begin::box_warp(t.rect_array(), [a, b, c, d])
}

pub(super) fn prepare_mesh(app: &mut PhotocraftApp) {
    let Some(pv) = app.transform_preview.as_ref() else { return };
    let Some(clip) = pv.clip.as_ref() else { return };
    let dragging = app.ui.transform.as_ref().is_some_and(|t| t.session.dragging());
    let warp = app.ui.transform.as_ref().and_then(|t| t.session.warp()).map(|w| &w.warp);
    if warp.is_none() && clip.mesh_base.is_none() {
        return;
    }
    let pixels = if let Some((warp, source)) = warp.zip(ClipSource::new(app)).filter(|(_, s)| s.after.is_some() || s.stationary) {
        if clip.mesh_base.as_ref().is_some_and(|old| old.revision == source.revision && old.warp == *warp && old.dragging == dragging) {
            return;
        }
        // A visible clipping member has its own sampling map.
        if !source.clip.empty_over_base(source.doc) {
            None
        } else if pv.styled.is_some() && app.ui.transform.as_ref().is_some_and(|t| follows_box(t, warp)) {
            // A document mask can split an enlarged texel. A position-
            // dependent blend also needs the document's origin. Use the
            // very same budgeted draw as the box until the mesh changes.
            Some((source.revision, warp.clone(), None))
        } else {
            source.mesh_pixels(app, warp).map(|p| (source.revision, warp.clone(), Some(p)))
        }
    } else {
        None
    };
    let session = pv.session;
    if let Some(clip) = app.transform_preview.as_mut().and_then(|pv| pv.clip.as_mut()) {
        clip.mesh_base = pixels.map(|(revision, warp, p)| {
            let texture = p.map(|p| PreviewTextures::new(&mut app.texture_serials, format!("transform-{session}-mesh"), p));
            Box::new(MeshBase { revision, warp, dragging, texture })
        });
    }
}

impl ClipSource<'_> {
    fn mesh_pixels(&self, app: &PhotocraftApp, warp: &Warp) -> Option<PreviewPixels> {
        let pv = app.transform_preview.as_ref()?;
        let t = app.ui.transform.as_ref()?;
        let frame = StyledFrame::new(&pv.textures, super::draw::texture_quad(t, pv), [pv.doc.size.width, pv.doc.size.height], 1.);
        let budget = frame.budget.pixels(self.pixel_cost_ns(), t.session.dragging()) as usize;
        let mut level = 0;
        let mut previous = usize::MAX;
        let (image, uv) = loop {
            let pair = pv.textures.level_image(level)?;
            if pair.0.pixels.len() <= budget.max(1) {
                break pair;
            }
            if pair.0.pixels.len() >= previous {
                return None;
            }
            previous = pair.0.pixels.len();
            level += 1;
        };
        let [width, height] = image.size;
        let area = Rect::from_xywh(0, 0, width as u32, height as u32);
        let scale = width as f64 * f64::from(uv[0]) / (warp.bounds[2] - warp.bounds[0]);
        let sy = height as f64 * f64::from(uv[1]) / (warp.bounds[3] - warp.bounds[1]);
        if !scale.is_finite() || !sy.is_finite() || scale <= 0. || sy <= 0. {
            return None;
        }
        let mut work = transform_fx::work_layer(self.layer, scale);
        // The mesh itself carries the base's opacity and fill.
        work.opacity = 1.;
        work.fill_opacity = 1.;
        let s = work.surface_mut()?;
        let mut row = Vec::with_capacity(width * 4);
        for (y, line) in image.pixels.chunks_exact(width).enumerate() {
            row.clear();
            row.extend(line.iter().flat_map(|c| c.to_srgba_unmultiplied().map(|v| f32::from(v) / 255.)));
            s.write_region(Rect::from_xywh(0, y as i32, width as u32, 1), &row);
        }
        let result = self.draw_group(work, area, area, scale, Some((warp, sy)));
        Some(PreviewPixels::new(result, uv))
    }
}

/// A hard vector has no halo. Keep the original document's outside value,
/// including inversion and both densities, by asking the compositor for
/// its default at that same origin with no pixels to materialise.
fn hard_at_destination(layer: &mut Layer, canvas: Rect, shown: Rect, sample: &impl Fn(i32, i32) -> (i32, i32)) -> LayerMask {
    use photocraft_geom::TILE_SIZE;
    use photocraft_vector::{CompiledVectorMask, feather};
    let mut dest = LayerMask::reveal_all();
    let origin = Rect::from_xywh(canvas.x0, canvas.y0, 0, 0);
    let outside = photocraft_compose::masks::combined_mask(layer, origin).map_or(1., |s| s.sample_channel(canvas.x0, canvas.y0, 0));
    // The compositor includes painted tiles only where the vector
    // reveals the exterior. Check that independently of the pixel
    // mask's own default, which may be black.
    let painted = if let Some(m) = layer.mask.as_ref().filter(|m| m.enabled) { feather::grow(m.surface.content_bounds(), 0.) } else { Rect::EMPTY };
    let reveal = if !painted.is_empty() && outside == 0. {
        let pixel = layer.mask.take();
        let vector = photocraft_compose::masks::combined_mask(layer, origin);
        layer.mask = pixel;
        vector.is_some_and(|s| s.sample_channel(canvas.x0, canvas.y0, 0) > 0.)
    } else {
        true
    };
    let Some(vector) = layer.vector_mask.as_ref() else { return dest };
    let path = feather::path_area(&vector.path, 0.);
    let support = if reveal || vector.density < 1. { path.union(&painted) } else { path }.intersect(&canvas);
    // Coverage is a floating-point prefix sum from the source block's
    // left edge. Keep that edge even for a narrow view. Zero-halo masks
    // in build_blocks span the shorter axis, splitting landscape masks
    // into columns at the dense three-plane budget.
    let limit = (TILE_SIZE as u64).pow(2);
    let samples = photocraft_rgb8::masks::MAX_MASK_WORKING_BYTES / (3 * std::mem::size_of::<f32>() as u64);
    let (width, height) = (u64::from(support.width()), u64::from(support.height()));
    let stride = if width <= height { width } else { width.min(samples / height.max(1)) }.max(1);
    if stride > limit || width.min(height) > limit {
        // An extreme scanline or a mask that can need square blocks
        // cannot be safely cropped by this bounded reader.
        if let Some(surface) = photocraft_compose::masks::combined_mask(layer, canvas) {
            return surface_at_destination(&LayerMask { surface, ..LayerMask::reveal_all() }, shown, sample);
        }
        return dest;
    }
    let stride = stride as i32;
    let compiled = CompiledVectorMask::new(vector);
    let mut sites = Vec::new();
    let mut values = Vec::new();
    for tile in shown.tiles() {
        let dst = tile.rect().intersect(&shown);
        sites.clear();
        values.clear();
        for y in dst.y0..dst.y1 {
            for x in dst.x0..dst.x1 {
                sites.push(sample(x, y));
            }
        }
        // A reduced frame or a mesh can span a much larger source. Split
        // the requests before their source window exceeds one tile of work.
        let mut remaining = sites.as_slice();
        while !remaining.is_empty() {
            let mut area = Rect::EMPTY;
            let mut n = 0;
            for &(x, y) in remaining {
                if support.contains(x, y) {
                    let left = x - (x - support.x0) % stride;
                    let next = area.union(&Rect::new(left, y, x + 1, y + 1));
                    if (!area.is_empty() && left != area.x0) || next.size().area() > limit {
                        break;
                    }
                    area = next;
                }
                n += 1;
            }
            let (read, rest) = remaining.split_at(n);
            remaining = rest;
            let data = if area.is_empty() { None } else { photocraft_rgb8::masks::sample(layer, area, None, |_| compiled.render_sequential(area)) };
            for &(x, y) in read {
                let v = if let Some(data) = &data
                    && area.contains(x, y)
                {
                    let i = (y - area.y0) as usize * area.width() as usize + (x - area.x0) as usize;
                    // combined_mask encodes the product once, before the
                    // preview samples the resulting channel at unit density.
                    let mut bytes = [0; 2];
                    let format = photocraft_color::SampleType::U16;
                    photocraft_color::write_sample(&mut bytes, format, 0, data[i]);
                    photocraft_color::read_sample(&bytes, format, 0)
                } else {
                    outside
                };
                values.push(1. - (1. - v));
            }
            if let Some(data) = data {
                photocraft_raster::scratch::give(data);
            }
        }
        dest.surface.write_region(dst, &values);
    }
    dest
}

fn surface_at_destination(mask: &LayerMask, shown: Rect, sample: &impl Fn(i32, i32) -> (i32, i32)) -> LayerMask {
    let mut dest = LayerMask::reveal_all();
    let mut row = [0.; photocraft_geom::TILE_SIZE as usize];
    for y in shown.y0..shown.y1 {
        let mut x = shown.x0;
        while x < shown.x1 {
            let end = x.saturating_add(row.len() as i32).min(shown.x1);
            let values = &mut row[..(end - x) as usize];
            for (v, at) in values.iter_mut().zip(x..end) {
                let (u, vv) = sample(at, y);
                *v = mask.value(u, vv);
            }
            dest.surface.write_region(Rect::new(x, y, end, y + 1), values);
            x = end;
        }
    }
    dest
}

/// Match the preview's byte masks in document coordinates. Resolved
/// surfaces need one row of scratch, deferred vectors one bounded tile.
fn at_destination(layer: &mut Layer, shown: Rect, canvas: Rect, sample: &impl Fn(i32, i32) -> (i32, i32)) {
    if layer.vector_mask.is_some() {
        layer.mask = Some(hard_at_destination(layer, canvas, shown, sample));
        layer.vector_mask = None;
    } else if let Some(mask) = layer.mask.as_ref().filter(|m| m.enabled) {
        layer.mask = Some(surface_at_destination(mask, shown, sample));
    }
    for child in layer.children_mut().into_iter().flatten() {
        at_destination(child, shown, canvas, sample);
    }
}

#[cfg(test)]
mod mask_tests {
    use super::*;
    use photocraft_doc::{Path, Subpath};

    #[test]
    fn sampled_hard_masks_match_the_original_combined_coverage() {
        let canvas = Rect::new(7, 3, 301, 81);
        for inverted in [false, true] {
            for (pixel, black) in [(false, false), (true, false), (true, true)] {
                let mut layer = Layer::raster("masked", PixelFormat::RGBA8);
                let mut path = Path::new(vec![Subpath::polygon(&[(-24., 8.5), (257.5, 8.5), (257.5, 50.5), (-24., 50.5)])]);
                path.inverted = inverted;
                layer.vector_mask = Some(VectorMask { density: if black { 1. } else { 0.71 }, ..VectorMask::new(path) });
                if pixel {
                    let mut m = if black { LayerMask::hide_all() } else { LayerMask { density: 0.67, ..LayerMask::reveal_all() } };
                    m.surface.fill_rect(Rect::new(22, 11, 317, 57), &[0.31]);
                    layer.mask = Some(m);
                }
                let original = LayerMask { surface: photocraft_compose::masks::combined_mask(&layer, canvas).unwrap(), ..LayerMask::reveal_all() };
                for scale in [1., 0.625] {
                    let shown = Rect::new(-9, -11, 315, 92);
                    let sample = |x: i32, y: i32| {
                        let at = |p: i32| ((f64::from(p) + 0.5) / scale).floor() as i32;
                        (at(x), at(y))
                    };
                    let mut expected = LayerMask::reveal_all();
                    for y in shown.y0..shown.y1 {
                        let row: Vec<_> = (shown.x0..shown.x1)
                            .map(|x| {
                                let (u, v) = sample(x, y);
                                original.value(u, v)
                            })
                            .collect();
                        expected.surface.write_region(Rect::new(shown.x0, y, shown.x1, y + 1), &row);
                    }
                    let mut work = layer.clone();
                    super::super::preview::prepare_clip_masks(&mut work, canvas);
                    at_destination(&mut work, shown, canvas, &sample);
                    assert!(work.vector_mask.is_none());
                    let actual = work.mask.as_ref().unwrap();
                    assert!(
                        actual.surface.read_region(shown) == expected.surface.read_region(shown),
                        "scale={scale}, inverted={inverted}, pixel={pixel}, black={black}"
                    );
                }
            }
        }
    }

    #[test]
    fn a_narrow_destination_keeps_diagonal_coverage_from_the_left() {
        let canvas = Rect::new(0, 0, 341, 311);
        let shown = Rect::new(278, 6, 303, 302);
        let mut layer = Layer::raster("diagonal", PixelFormat::RGBA8);
        let mut points = vec![(0.3, 1.7), (279.9, 1.7), (301.1, 307.4), (0.3, 307.4)];
        for i in (1..=100).rev() {
            points.push((if i % 2 == 0 { 235.3 } else { 3.7 }, i as f64 * 3.05));
        }
        let path = Path::new(vec![Subpath::polygon(&points)]);
        layer.vector_mask = Some(VectorMask::new(path));
        let original = LayerMask { surface: photocraft_compose::masks::combined_mask(&layer, canvas).unwrap(), ..LayerMask::reveal_all() };
        let mut expected = LayerMask::reveal_all();
        let coverage = original.surface.read_region(shown);
        assert!(coverage.iter().any(|&v| v > 0. && v < 1.));
        expected.surface.write_region(shown, &coverage);
        super::super::preview::prepare_clip_masks(&mut layer, canvas);
        at_destination(&mut layer, shown, canvas, &|x, y| (x, y));
        assert!(layer.mask.unwrap().surface.read_region(shown) == expected.surface.read_region(shown));
    }

    #[test]
    fn a_small_clipping_preview_defers_only_unfeathered_vectors() {
        let mut base = Layer::raster("ink", PixelFormat::RGBA8);
        let red = base.id;
        let ink = Rect::new(7, 13, 39, 45);
        base.surface_mut().unwrap().fill_rect(ink, &[1., 0., 0., 1.]);
        let mut member = Layer::raster("empty", PixelFormat::RGBA8);
        member.clipped = true;
        let mut doc = Document::new("", photocraft_geom::Size::new(320, 320), ColorMode::Rgb, photocraft_color::SampleType::U8);
        doc.layers.push(base);
        doc.layers.push(member);
        for (vector, pixel) in [(0., 0.), (1., 0.), (0., 1.)] {
            let mut adjustment = Layer::new("adjustment", LayerContent::Adjustment(photocraft_doc::Adjustment::Invert));
            let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (320., 0.), (320., 320.), (0., 320.)])]);
            adjustment.vector_mask = Some(VectorMask { feather: vector, ..VectorMask::new(path) });
            if pixel > 0. {
                adjustment.mask = Some(LayerMask { feather: pixel, ..LayerMask::reveal_all() });
            }
            doc.layers.push(adjustment);
        }
        let clip = ClipPreview::of(&doc, red, ink, 1024);
        let layers = &clip.after.as_ref().unwrap().layers;
        assert_eq!(layers.len(), 3);
        assert!(layers[0].mask.is_none() && layers[0].vector_mask.is_some());
        for soft in &layers[1..] {
            assert!(soft.vector_mask.is_none() && soft.mask.as_ref().unwrap().surface.tile_count() > 0);
        }
    }
}
