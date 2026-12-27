//! RGB8 permissions for ordinary final blends and rectangle mask reads.
//! Layer addresses are used only while planning and encoding the borrowed document.
//! They never escape into a persistent cache or identify an auxiliary draw.
use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use photocraft_color::{ColorMode, SampleType};
use photocraft_compose::{self as compose, advanced, effects, masks};
use photocraft_doc::{Document, Layer};
use photocraft_geom::Rect;
use photocraft_rgb8::policy::{self, Inputs, Step, clipping_groups};

/// Private document flag shared with compose.wgsl's F_EIGHT_BIT (33554432u).
pub(crate) const F_EIGHT_BIT: u32 = 33_554_432;

#[derive(Default)]
pub(crate) struct Steps {
    pub passes: HashMap<*const Layer, usize>,
    /// Group mix to all its mask reads in the same clipping unit.
    /// Checkpoints cannot split this unit. Only the original mix owns an upload.
    pub clip_masks: HashMap<usize, Vec<usize>>,
    /// Share the plan's fitted stroke, including a completely empty one.
    pub strokes: HashMap<*const Layer, std::sync::Arc<photocraft_raster::Surface>>,
    uniform: bool,
}

impl Steps {
    /// Finalize once, while all layer addresses still refer to the plan's
    /// document. If every visible input is a spatial constant, one sample
    /// gives the exact decisions for all windows, regardless of stack depth.
    pub fn finish(mut self, doc: &Document) -> Self {
        self.uniform = self.passes.is_empty()
            || doc.layers.iter().filter(|l| l.visible).all(|l| {
                self.passes.contains_key(&std::ptr::from_ref(l))
                    && l.surface().is_some_and(|s| s.tile_count() == 0)
                    && l.mask.as_ref().is_none_or(|m| !m.enabled || m.surface.tile_count() == 0)
                    && !matches!(&l.content, photocraft_doc::LayerContent::Smart(so)
                    if so.filter_mask.as_ref().is_some_and(|m| m.surface.tile_count() > 0))
            });
        self
    }

    pub fn side(&self, page: u32) -> u32 {
        if self.uniform { page } else { window_side(page, self.passes.len()) }
    }
}

// The U16 surface and its R16F upload can both lose the distinction
// between an exact byte and a nearby general sample. Decide before either.
fn mask_bytes(values: &[f32], rect: Rect) -> Step {
    let mut bits = vec![0; values.len().div_ceil(64)];
    let mut count = 0;
    for (i, &v) in values.iter().enumerate() {
        if policy::byte_of(v).is_some() {
            bits[i / 64] |= 1u64 << (i % 64);
            count += 1;
        }
    }
    if count == 0 {
        Step::Disabled
    } else if count == values.len() {
        Step::Safe
    } else {
        Step::Mixed(bits.into(), rect)
    }
}

type GroupMasks = HashMap<*const Layer, Step>;

/// Exact read radius for the only 1 px group feather GroupFeather accepts:
/// sigma² = 7/6 gives BoxPass r = 0, so three passes read 3(r+1) = 3.
/// U has no public vector::feather::reach; any other sigma falls back.
fn one_pixel_feather_reach(sigma: f32) -> usize {
    if (sigma * sigma - 7.0 / 6.0).abs() < 1e-4 { 3 } else { 0 }
}

pub(crate) fn feathered_group(doc: &Document, layer: &Layer) -> Option<photocraft_raster::Surface> {
    use photocraft_vector::{CompiledVectorMask, feather};
    let native = crate::fx::rgb8(doc.mode, doc.depth);
    photocraft_rgb8::masks::GroupFeather::new(layer, doc.bounds(), native, feather::feather_sigma, one_pixel_feather_reach, feather::path_area)
        .map(|mask| mask.surface(CompiledVectorMask::new, CompiledVectorMask::render_sequential, feather::gaussian))
}

fn analyze(doc: &Document, layers: &[Layer], rect: Rect, groups: Option<(&Steps, &RefCell<GroupMasks>)>) -> Rc<[Step]> {
    let canvas = doc.bounds();
    let mask = |l: &Layer, r| {
        let feathered = masks::has_feather(l).then(|| feathered_group(doc, l).or_else(|| masks::combined_mask(l, canvas))).flatten();
        photocraft_rgb8::masks::sample(l, r, feathered, |vm| photocraft_vector::vector_mask_values(vm, r))
    };
    let inputs = Inputs {
        canvas,
        angle: doc.global_light.angle,
        curve: compose::adjust::contour_curve_lut,
        mask: &mask,
        group_mask: &|l, r, clipped| {
            // The old prefix may have a different sibling run from the live document.
            let group = photocraft_rgb8::rectangles::sample_group(
                l,
                crate::fx::rgb8(doc.mode, doc.depth),
                clipped,
                r,
                |vm| photocraft_rgb8::rectangles::Rectangles::new(&vm.path),
                |window| mask(l, window),
            );
            if let Some((steps, groups)) = groups
                && r == rect
                && group.hard_rectangle
                && steps.passes.contains_key(&std::ptr::from_ref(l))
                && let Some(values) = &group.values
            {
                // The rectangle sampler emits integer cell counts / 255.
                // A clipping base used the general sampler, even if hidden.
                groups.borrow_mut().entry(std::ptr::from_ref(l)).or_insert_with(|| if clipped { mask_bytes(values, r) } else { Step::Safe });
            }
            group
        },
        shape: &|l, r| {
            if l.clipped
                && !policy::has_effects(l)
                && compose::split_layer_fill(l)
                && let photocraft_doc::LayerContent::Shape(sh) = &l.content
            {
                if let Some(stroke) = groups.and_then(|(steps, _)| steps.strokes.get(&std::ptr::from_ref(l))) {
                    return stroke.read_region(r).as_chunks::<4>().0.iter().map(|p| p[3]).collect();
                }
                return policy::split_ink(sh, canvas, r, |part| {
                    let c = photocraft_vector::CompiledShape::new(part, photocraft_vector::DEFAULT_TOLERANCE, canvas);
                    (c.bounds(), move |r| c.render_rgba(r))
                });
            }
            compose::layer_shape(doc, l, r)
        },
        source: advanced::effects_source,
        shapeless: advanced::shapeless,
        stroke: &|l| compose::shape_split::frame_stroke(l, canvas, doc.depth),
        margin: effects::margin,
        reach: &compose::effects_reach,
    };
    policy::analyze(layers, rect, &inputs)
}

/// Identical base layers can require different results after a suffix edit.
/// Compare the actual decisions, so unrelated edits still hit the checkpoint.
pub(crate) fn same_prefix(doc: &Document, old: &[Layer], end: usize, rect: Rect) -> bool {
    if doc.mode != ColorMode::Rgb || doc.depth != SampleType::U8 {
        return true;
    }
    let units = clipping_groups(&old[..end]).count();
    rect.tiles().all(|tile| {
        let r = tile.rect().intersect(&rect);
        // Checkpoints end at complete, unchanged clipping runs. Their mask
        // bytes cannot depend on the suffix, unlike their child permissions.
        let before = analyze(doc, old, r, None);
        let after = analyze(doc, &doc.layers, r, None);
        before.get(..units) == after.get(..units)
    })
}

fn assign(layers: &[Layer], choices: &[Step], steps: &Steps, groups: &GroupMasks, out: &mut HashMap<usize, Step>) {
    for ((i, _), choice) in clipping_groups(layers).zip(choices) {
        let l = &layers[i];
        let key = std::ptr::from_ref(l);
        let permission = match choice {
            Step::Disabled => continue,
            Step::Group(children) => {
                assign(l.children().unwrap_or_default(), children, steps, groups, out);
                let Some(mask) = groups.get(&key) else { continue };
                mask
            }
            _ => choice,
        };
        if let Some(&index) = steps.passes.get(&key) {
            out.insert(index, permission.clone());
        }
    }
}

struct Tile {
    rect: Rect,
    choices: HashMap<usize, Step>,
}

impl Tile {
    fn constant(&self, start: usize, len: usize) -> Option<u8> {
        let mut bits = 0;
        for k in 0..len {
            match self.choices.get(&(start + k)) {
                Some(Step::Safe) => bits |= 1 << k,
                Some(Step::Mixed(..)) => return None,
                _ => {}
            }
        }
        Some(bits)
    }

    fn pack(&self, start: usize, len: usize, region: Rect, pixels: &mut [u8]) {
        let stride = (region.width() as usize).div_ceil(2);
        for k in 0..len {
            let Some(step) = self.choices.get(&(start + k)) else { continue };
            for y in self.rect.y0..self.rect.y1 {
                let row = (y - self.rect.y0) as usize * self.rect.width() as usize;
                let dst = (y - region.y0) as usize * stride;
                for x in self.rect.x0..self.rect.x1 {
                    if step.permits(row + (x - self.rect.x0) as usize) {
                        let dx = (x - region.x0) as usize;
                        pixels[dst + dx / 2] |= 1 << (4 * (dx % 2) + k);
                    }
                }
            }
        }
    }
}

fn analyze_tiles(doc: &Document, steps: &Steps, region: Rect) -> Vec<Tile> {
    let region = if steps.uniform { Rect::from_xywh(region.x0, region.y0, 1, 1) } else { region };
    region
        .tiles()
        .map(|tile| {
            let rect = region.intersect(&tile.rect());
            let mut t = Tile { rect, choices: HashMap::new() };
            let groups = RefCell::new(GroupMasks::new());
            let choices = analyze(doc, &doc.layers, rect, Some((steps, &groups)));
            assign(&doc.layers, &choices, steps, &groups.into_inner(), &mut t.choices);
            t
        })
        .collect()
}

fn decisions<'a>(tiles: &'a [Tile], runs: &'a [usize], first: usize) -> impl Iterator<Item = (usize, usize, Option<u8>)> + 'a {
    let mut next = first;
    std::iter::from_fn(move || {
        let start = next;
        let len = (*runs.get(start)?).max(1);
        next += len;
        let constant = tiles.first().and_then(|t| t.constant(start, len)).filter(|&k| tiles.iter().all(|t| t.constant(start, len) == Some(k)));
        Some((start, len, constant))
    })
}

// R8, two pixels per byte. Account for a padded staging row as well as
// the packed texture's footprint when bounding a window.
fn upload_bytes(w: u32, h: u32) -> u64 {
    u64::from(w.div_ceil(2).next_multiple_of(wgpu::COPY_BYTES_PER_ROW_ALIGNMENT)) * u64::from(h)
}

/// Always a divisor of the texture page, even on the smallest devices.
/// The step count bounds mixed uploads and per-pixel analysis scratch.
pub(crate) fn window_side(page: u32, steps: usize) -> u32 {
    let mut side = page;
    while side > 1 && upload_bytes(side, side).saturating_mul(steps as u64) > 32 << 20 {
        side /= 2;
    }
    side
}

/// The caller owns encode's command buffer. It cannot be flushed in pieces.
/// Only when the upper bound is too high, count actual mixed runs before
/// any upload or output. A mixed batch uses just one texture.
pub(crate) fn check_uploads(doc: &Document, steps: &Steps, runs: &[usize], region: Rect, side: u32, limit: u64) -> Result<(), crate::Unsupported> {
    if steps.uniform || side == 1 {
        return Ok(());
    }
    let count = super::paging::grid_rect_count(region, side)?;
    let maximum = upload_bytes(side, side).saturating_mul(count as u64).saturating_mul(steps.passes.len() as u64);
    if maximum > limit {
        let mut remaining = limit;
        for r in super::paging::grid_windows(region, side) {
            if r.width() == 1 && r.height() == 1 {
                continue;
            }
            let tiles = analyze_tiles(doc, steps, r);
            let mixed = decisions(&tiles, runs, 0).filter(|(_, _, c)| c.is_none()).count();
            remaining = remaining
                .checked_sub(upload_bytes(r.width(), r.height()).saturating_mul(mixed as u64))
                .ok_or_else(|| crate::Unsupported("RGB8 mask uploads exceed a single encoder's staging limit".into()))?;
        }
    }
    Ok(())
}

/// Word 3 is either the four constant permission bits or bit 4 selecting
/// two packed pixels per R8 texel. Only the latter needs the map rectangle.
#[derive(Clone)]
pub(crate) struct Run {
    bits: u32,
    pub view: Option<wgpu::TextureView>,
    region: Rect,
}

impl Run {
    pub fn write(&self, record: &mut [u8]) {
        record[12..16].copy_from_slice(&self.bits.to_le_bytes());
        if self.view.is_some() {
            let r = self.region;
            for (slot, n) in record[144..160].as_chunks_mut::<4>().0.iter_mut().zip([r.x0, r.y0, r.width() as i32, r.height() as i32]) {
                slot.copy_from_slice(&n.to_le_bytes());
            }
        }
    }
}

#[derive(Default)]
pub(crate) struct Window {
    pub active: HashMap<usize, Run>,
    pub bytes: u64,
    pub staged: u64,
}

impl Window {
    pub fn build(device: &wgpu::Device, queue: &wgpu::Queue, doc: &Document, steps: &Steps, runs: &[usize], region: Rect, first: usize) -> Self {
        let mut window = Self::default();
        if steps.passes.is_empty() {
            return window;
        }
        let tiles = analyze_tiles(doc, steps, region);
        for (start, len, constant) in decisions(&tiles, runs, first) {
            if constant != Some(0) {
                let view = if constant.is_none() {
                    let width = region.width().div_ceil(2);
                    let height = region.height();
                    let mut pixels = vec![0; width as usize * height as usize];
                    for tile in &tiles {
                        tile.pack(start, len, region, &mut pixels);
                    }
                    window.bytes += pixels.len() as u64;
                    window.staged += upload_bytes(region.width(), height);
                    let size = wgpu::Extent3d { width, height, depth_or_array_layers: 1 };
                    let texture = device.create_texture(&wgpu::TextureDescriptor {
                        label: Some("pc_rgb8_steps"),
                        size,
                        mip_level_count: 1,
                        sample_count: 1,
                        dimension: wgpu::TextureDimension::D2,
                        format: wgpu::TextureFormat::R8Unorm,
                        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
                        view_formats: &[],
                    });
                    queue.write_texture(
                        texture.as_image_copy(),
                        &pixels,
                        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(width), rows_per_image: None },
                        size,
                    );
                    Some(texture.create_view(&Default::default()))
                } else {
                    None
                };
                let run = Run { bits: u32::from(constant.unwrap_or(16)), view, region };
                if let Some(reads) = steps.clip_masks.get(&start) {
                    // Share the view, bits and document origin without a second upload.
                    for &mask in reads {
                        window.active.insert(mask, run.clone());
                    }
                }
                window.active.insert(start, run);
            }
        }
        window
    }
}

#[test]
fn constant_stack_keeps_uniform_records_within_one_encoder() {
    use photocraft_doc::LayerContent;
    let mut doc = Document::new("defaults", photocraft_geom::Size::new(512, 512), ColorMode::Rgb, SampleType::U8);
    for _ in 0..4097 {
        let pixels = photocraft_raster::Surface::with_default(doc.pixel_format(), &[1.0; 4]);
        doc.layers.push(Layer::new("plain", LayerContent::Raster(pixels)));
    }
    // No device, commands, uploads or full-sized pixel analysis. Count the
    // repeated uniform records from the actual pass list and render grid.
    let (plan, steps) = crate::plan::with_steps(&doc).unwrap();
    let side = steps.side(crate::consts::PAGE);
    let windows = crate::paging::grid_rect_count(doc.bounds(), side).unwrap();
    let bytes = windows as u64 * crate::paging::uniform_buffer_len(1, plan.passes.len(), u64::MAX).unwrap() as u64;
    assert!(bytes < crate::consts::FLUSH_BYTES, "{side}px, {windows} windows, {bytes} uniform bytes");
    let budget = |side| crate::paging::after_uniforms(doc.bounds(), side, crate::consts::CHUNK, plan.passes.len(), bytes);
    assert_eq!(budget(side).unwrap(), 0);
    assert!(budget(window_side(crate::consts::PAGE, steps.passes.len())).is_err());
}

#[test]
fn rectangle_mask_uploads_charge_only_mixed_windows() {
    use photocraft_color::Color;
    use photocraft_doc::{Fill, LayerContent, Path, Subpath, VectorMask};
    use photocraft_geom::Size;

    // A solid fill has no ordinary blend permission. The only possible
    // mixed upload here is the pass-through group's mask proof.
    let mut doc = Document::new("mixed mask", Size::new(3, 2), ColorMode::Rgb, SampleType::U8);
    let mut group = Layer::group("window", vec![Layer::new("ink", LayerContent::Fill(Fill::Solid(Color::BLACK)))]);
    group.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(0.4, 0.0), (2.01, 0.0), (2.01, 2.0), (0.4, 2.0)])])));
    doc.layers.push(group);
    let fits = |d: &Document, rect, limit| {
        let (plan, steps) = crate::plan::with_steps(d).unwrap();
        check_uploads(d, &steps, &crate::batch::batch_runs(&plan), rect, 256, limit).is_ok()
    };
    assert!(fits(&doc, doc.bounds(), 0));
    let mut clip = Layer::raster("hidden", doc.pixel_format());
    clip.visible = false;
    clip.clipped = true;
    doc.layers.push(clip);
    let bytes = upload_bytes(3, 2);
    assert!(!fits(&doc, doc.bounds(), bytes - 1));
    assert!(fits(&doc, doc.bounds(), bytes));
    assert!(fits(&doc, Rect::new(2, 0, 3, 2), 0));
    // The isolated copy now reads the same mixed coverage without
    // allocating a second permission texture.
    doc.layers[1].visible = true;
    assert!(!fits(&doc, doc.bounds(), bytes - 1));
    assert!(fits(&doc, doc.bounds(), bytes));
    assert!(fits(&doc, Rect::new(2, 0, 3, 2), 0));
    // The inner mix, its own isolated mask and both outer replay reads
    // must still share one mixed upload, even with an unmasked parent.
    let outer = Layer::group("outer", doc.layers.to_vec());
    let mut clip = Layer::raster("outer clip", doc.pixel_format());
    clip.clipped = true;
    doc.layers = vec![outer, clip].into();
    assert!(!fits(&doc, doc.bounds(), bytes - 1));
    assert!(fits(&doc, doc.bounds(), bytes));
    assert!(fits(&doc, Rect::new(2, 0, 3, 2), 0));
}

#[test]
fn mixed_uploads_obey_the_encoder_budget_before_recording() {
    use photocraft_color::{BlendMode, PixelFormat};
    use photocraft_geom::Size;

    let mut doc = Document::new("permissions", Size::new(2, 1), ColorMode::Rgb, SampleType::U8);
    let mut base = Layer::raster("base", PixelFormat::RGBA8);
    base.surface_mut().unwrap().fill_rect(doc.bounds(), &[1.0; 4]);
    let mut overlay = Layer::raster("overlay", PixelFormat::RGBA8);
    overlay.blend = BlendMode::Overlay;
    overlay.surface_mut().unwrap().fill_rect(doc.bounds(), &[1.0; 4]);
    doc.layers.extend([base, overlay]);
    let fits = |d: &Document, limit| {
        let (plan, steps) = crate::plan::with_steps(d).unwrap();
        check_uploads(d, &steps, &crate::batch::batch_runs(&plan), d.bounds(), 256, limit).is_ok()
    };
    assert!(fits(&doc, 0));
    doc.layers[1].surface_mut().unwrap().write_pixel(1, 0, &[0.0; 4]);
    assert!(!fits(&doc, 0));
    assert!(fits(&doc, upload_bytes(2, 1)));
    let page = crate::consts::PAGE;
    let deep = window_side(page, 4096);
    assert!(deep < window_side(page, 1));
    assert!(upload_bytes(deep, deep) * 4096 <= crate::consts::FLUSH_BYTES);
}
