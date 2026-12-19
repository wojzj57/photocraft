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
    /// A whole native raster whose soft adjustments can be sampled
    /// independently at translated document positions.
    can_translate: bool,
    /// An empty run whose adjustments are deferred to the styled pass.
    deferred_empty: bool,
    /// The style pass feathers the linked path after translating it.
    placed_feather: bool,
    /// The upper adjustments that the placed pass composites once at the
    /// destination, prepared with the entry into that pass. A base opacity
    /// edit with unchanged eligibility keeps it; only an exit or a real
    /// invalidation drops it. `after` stays unchanged.
    placed_after: Option<StyledStack>,
    /// Structural eligibility of the live upper layers at entry: a
    /// following edit re-checks it without copying a key or a stack. A
    /// budget rejection can still leave this true with `placed_after` None,
    /// so later edits with the same shape do not prepare the same stack.
    placed_shaped: bool,
    /// Leave the original adjusted texture in place while the style
    /// pass reads native texels directly from the held raster.
    direct: bool,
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
            can_translate: false,
            deferred_empty: false,
            placed_feather: false,
            placed_after: None,
            placed_shaped: false,
            direct: false,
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

    /// A standalone base can need the destination mask pass even when
    /// its adjustments must stay on the moving texture.
    pub(super) fn grouped(&self) -> bool {
        self.group.is_some() || self.after.is_some() || self.separate_masks()
    }

    pub(super) fn carries_adjustments(&self) -> bool {
        (self.after.is_none() || self.direct) && self.adjustments.active()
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
        let plain = self.group.as_ref().filter(|group| group.raster_base(doc, id).is_some_and(|l| !effects::has_effects(l)));
        let independent = plain.is_some_and(|group| group.independent(doc));
        // A hidden member or an empty ordinary raster contributes nothing
        // in compose_group. The base can still carry its adjustments, even
        // when one temporarily stops contributing and then returns.
        let empty = self.group.as_ref().is_some_and(|group| group.empty_over_base(doc));
        // A transparent member can be skipped by the mesh without
        // changing where the styled group evaluates its adjustments.
        let bake = empty && self.group.as_ref().is_some_and(|g| g.plain_run(doc));
        self.deferred_empty = empty && !bake;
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
        let bare = (self.group.is_some() && !keep) || layer.is_some_and(effects::has_effects);
        let adjustments_changed = self.adjustments.follow(doc, id, bare);
        // This Layer must see the sampled base colour. A visible member
        // must also receive the adjustments over the entire clipping run.
        let was_after = self.after.is_some();
        let stationary =
            layer.is_some_and(|l| l.mask.as_ref().is_some_and(|m| m.enabled && !m.linked) || l.vector_mask.as_ref().is_some_and(|m| m.enabled && !m.linked));
        let translating = self.can_translate && was_after;
        // Enabling a linked mask leaves the translation sampler. Keep
        // following what was baked into the base until the mask is gone.
        // A held raster keeps its linked coverage when a live edit
        // suspends the destination pass (for example, a change of
        // opacity). Keep comparing that input independently of the pass.
        let held_base = self.group.is_none()
            && self.adjustments.tracking()
            && self.frame == doc.bounds()
            && self.frame.width().max(self.frame.height()) as usize <= self.max_side
            && SOLO.raster_base(doc, id).is_some_and(|l| !effects::has_effects(l) || (stationary && l.blend_if.is_default()));
        // Styles still use the stationary mask for their input shape.
        // They cannot take over the independent adjustment pass.
        let standalone = held_base
            && !bare
            && self.adjustments.active()
            && layer.is_some_and(|l| l.visible && l.blend_if.is_default() && l.opacity == 1. && l.fill_opacity == 1.)
            && doc.layers.iter().skip(1).any(|l| l.visible && super::preview::soft_group(l))
            && SOLO.independent(doc);
        self.can_translate = standalone && layer.is_some_and(|l| !is_masked(l));
        let after = (self.can_translate && translating)
            || (standalone && stationary)
            || (independent && (stationary || self.adjustments.masked_adjustment() || (self.adjustments.tracking() && (!bake || ranges.is_some()))));
        if !after {
            self.after = None;
        } else if !was_after || adjustments_changed {
            self.after = Some(StyledStack::new(doc, id));
        }
        let was_direct = self.direct;
        self.direct &= self.can_translate && after;
        let conditioned = ranges.filter(|_| self.carries_adjustments());
        // A covering layer can change which adjustments we draw here. It
        // cannot change which masks move with the base. Keep tracking the
        // linked subset even after the last stationary mask rejoins it.
        let masks = layer
            .filter(|_| plain.is_some() || conditioned.is_some() || held_base)
            .map(|l| MovingMasks::of(l, (plain.is_some() || (held_base && l.blend_if.is_default())) && stationary && conditioned.is_none()))
            .unwrap_or_default();
        let masks_changed = self.base_masks != masks;
        self.base_masks = masks;
        let applied = conditioned.map(|l| &l.blend_if);
        let ranges_changed = applied != self.base_ranges.as_ref();
        if ranges_changed {
            self.base_ranges = applied.cloned();
        }
        let refresh = (self.placed_feather && !held_base)
            || was_after != after
            || was_direct != self.direct
            || ((!after || self.direct) && adjustments_changed)
            || ranges_changed
            || masks_changed;
        if self.placed_feather && !refresh {
            // A base opacity edit needs no new moving image: re-check the
            // upper layers once. A change of eligibility in either
            // direction goes through the ordinary refresh, so the next
            // entry or exit restores source and stack together.
            let shaped = self.placed_shape(doc, id);
            if shaped != self.placed_shaped {
                self.placed_shaped = shaped;
                self.placed_feather = false;
                self.placed_after = None;
                return true;
            }
            return false;
        }
        if refresh {
            // The new moving image has its linked masks baked again. A
            // prepared destination stack cannot outlive the source, upper
            // layers or session that it was built for.
            self.placed_feather = false;
            self.placed_after = None;
        }
        refresh
    }

    /// Whether the live upper adjustment stack has the one soft group and
    /// unmasked direct adjustments the placed pass can composite once.
    fn placed_shape(&self, doc: &Document, id: LayerId) -> bool {
        self.carries_adjustments()
            && SOLO.raster_base(doc, id).is_some_and(|l| {
                l.visible
                    && l.blend_if.is_default()
                    && l.mask.as_ref().is_some_and(|m| m.enabled && !m.linked)
                    && l.vector_mask.as_ref().is_some_and(|v| v.enabled && v.linked && v.feather > 0.)
            })
            && SOLO.independent(doc)
            && {
                let mut groups = 0;
                doc.layers.iter().skip(1).filter(|l| l.visible).all(|l| match &l.content {
                    LayerContent::Adjustment(_) => l.mask.is_none() && l.vector_mask.is_none(),
                    LayerContent::Group(g) => {
                        groups += 1;
                        g.artboard.is_none()
                            && super::preview::soft_group(l)
                            && l.children().is_some_and(|children| {
                                children.iter().filter(|c| c.visible).all(|c| {
                                    matches!(c.content, LayerContent::Adjustment(_)) && c.mask.is_none() && c.vector_mask.is_none()
                                })
                            })
                    }
                    _ => false,
                }) && groups == 1
            }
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
    fn plain_pixels(l: &Layer) -> bool {
        matches!(l.content, LayerContent::Raster(_))
            && l.blend == BlendMode::Normal
            && l.advanced.is_default()
            && l.excluded_channels == 0
            && l.blend_if.ranges.iter().all(|[_, under]| under.is_full())
    }

    // Only the base determines which of its masks follow its pixels.
    // A change to a clipping member cannot take over that coverage.
    fn raster_base<'a>(&self, doc: &'a Document, id: LayerId) -> Option<&'a Layer> {
        let Self::Base { .. } = self else { return None };
        doc.layers.first().filter(|l| doc.mode == ColorMode::Rgb && doc.depth == photocraft_color::SampleType::U8 && l.id == id && Self::plain_pixels(l))
    }

    // A transparent default with no stored tiles proves this
    // ordinary raster contributes no covering pixels. A clipped
    // member still goes through the compositor with its own blend.
    fn transparent(l: &Layer) -> bool {
        l.frame.is_none()
            && l.advanced.is_default()
            && l.excluded_channels == 0
            && l.blend_if.is_default()
            && !effects::has_effects(l)
            && matches!(&l.content,LayerContent::Raster(s) if s.format()==PixelFormat::RGBA8 && s.tile_count()==0 && s.default_pixel().get(3)==Some(&0.))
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
        clipped.iter().all(|(id, px)| {
            doc.layer(*id).is_some_and(|l| {
                !l.visible || (Self::plain_pixels(l) && !effects::has_effects(l)) || (px.as_ref().is_some_and(|r| r.rect.is_empty()) && Self::transparent(l))
            })
        }) && doc
            .layers
            .iter()
            .skip(1 + clipped.len())
            .all(|l| adjustment(l) || (!clipped.is_empty() && !l.clipped && l.blend == BlendMode::Normal && Self::transparent(l)))
    }

    fn plain_run(&self, doc: &Document) -> bool {
        let Self::Base { clipped } = self else { return false };
        clipped.iter().all(|(id, _)| doc.layer(*id).is_some_and(|l| !l.visible || l.blend == BlendMode::Normal))
    }

    fn empty_over_base(&self, doc: &Document) -> bool {
        let Self::Base { clipped } = self else { return false };
        clipped.iter().all(|(id, pixels)| {
            doc.layer(*id).is_some_and(|l| {
                !l.visible
                    || (matches!(l.content, LayerContent::Raster(_))
                        && (l.blend == BlendMode::Normal || Self::transparent(l))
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

// A standalone base uses the same destination sampler with no members.
static SOLO: Group = Group::Base { clipped: Vec::new() };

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
    translated: bool,
    held: Option<(&'a Surface, i32, i32)>,
    feather_offset: Option<photocraft_geom::Affine>,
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
        let clip = preview.grouped().then(|| preview.group.as_ref().unwrap_or(&SOLO))?;
        let st = app.session.active().filter(|st| st.doc.id == pv.doc.id)?;
        let layer = st.doc.layer(LayerId(t.layer)).filter(|l| l.visible)?;
        // A deferred group mask already addresses the document. A
        // full-size native raster on an integer translation can sample
        // those tiles directly, including the identity transform.
        let native = preview.deferred_empty
            && preview.after.is_some()
            && preview.frame == st.doc.bounds()
            && t.placed.is_none()
            && t.content_aware.is_none()
            && pv.texture_frame.is_none()
            && pv.texture_rect.is_none()
            && native_grid(t, pv);
        Some(Self {
            doc: &st.doc,
            layer,
            clip,
            base_tested: preview.base_ranges.is_some(),
            in_place: t.untouched() && preview.frame == st.doc.bounds(),
            translated: preview.can_translate || native || (preview.placed_feather && preview.placed_after.is_some()),
            held: if preview.direct {
                let at = t.session.quad()[0];
                Some((pv.doc.layer(layer.id)?.surface()?, at.x as i32, at.y as i32))
            } else {
                None
            },
            stationary: preview.separate_masks(),
            feather_offset: preview.placed_feather.then(|| {
                let p = t.session.quad()[0];
                photocraft_geom::Affine::translate(p.x, p.y)
            }),
            after: preview.after.as_ref().or(preview.placed_after.as_ref()),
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
        if let Some((held, dx, dy)) = self.held {
            // At exact integer pixel centres the sampler only does the
            // Color32 round trip. Outside the held frame keep transparent
            // pixels, even when the layer extends beyond the document.
            let dest = area.intersect(&self.doc.bounds().translate(dx, dy));
            let s = work.surface_mut()?;
            let mut row = vec![[0; 4]; dest.width() as usize];
            let mut flat = Vec::with_capacity(row.len() * 4);
            for y in dest.y0..dest.y1 {
                let band = Rect::new(dest.x0, y, dest.x1, y + 1);
                held.read_rgba8_into(band.translate(dx.saturating_neg(), dy.saturating_neg()), &mut row);
                flat.clear();
                flat.extend(
                    row.iter().flat_map(|&[r, g, b, a]| egui::Color32::from_rgba_unmultiplied(r, g, b, a).to_srgba_unmultiplied().map(|v| f32::from(v) / 255.)),
                );
                s.write_region(band, &flat);
            }
        } else if let Some(s) = work.surface_mut() {
            let flat: Vec<f32> = content.texels.iter().flat_map(|p| *p).collect();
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
            if let Some(offset) = &self.feather_offset {
                // A translated path can meet a different document edge.
                // Resolve both masks together on that original-sized grid.
                work.vector_mask = self.layer.vector_mask.clone();
                if let Some(v) = &mut work.vector_mask {
                    v.path = v.path.transform(offset);
                }
                super::preview::prepare_clip_masks(&mut work, self.doc.bounds());
            } else {
                work.vector_mask = self.layer.vector_mask.as_ref().filter(|m| m.enabled && !m.linked).cloned();
                super::preview::prepare_clip_masks(&mut work, self.doc.bounds());
                at_destination(&mut work, shown, self.doc.bounds(), &sample);
            }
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
        let same_grid =
            mesh.is_none() && s == 1. && ((self.in_place && shown == self.doc.bounds()) || (self.translated && self.doc.bounds().contains_rect(&shown)));
        for (mut adjustment, original) in self.after.into_iter().flat_map(|a| a.layers.iter().cloned().zip(&a.original)) {
            if same_grid && *original {
                // The group's U16 tiles already address this grid. A child's
                // own unfeathered GRAY8 pixel mask also addresses it: keep
                // that surface and its density. Resolved U16 coverage,
                // deferred vectors and every descendant keep the ordinary
                // destination path.
                for child in adjustment.children_mut().into_iter().flatten() {
                    on_original_grid(child, shown, self.doc.bounds(), &sample);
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

fn native_grid(t: &super::FreeTransform, pv: &super::OpenPreview) -> bool {
    let [[x, y], b, c, d] = t.quad_array();
    let (w, h) = (pv.doc.size.width, pv.doc.size.height);
    let (r, bottom) = (x + f64::from(w), y + f64::from(h));
    t.rect_array() == [0., 0., f64::from(w), f64::from(h)]
        && x.fract() == 0.
        && y.fract() == 0.
        && b == [r, y]
        && c == [r, bottom]
        && d == [x, bottom]
        && pv.textures.level_image(0).is_some_and(|(image, uv)| uv == [1., 1.] && image.size == [w as usize, h as usize])
}

/// Use the same source, effect reach and live budget as the styled
/// draw. Even a layer without effects needs the sampler's border.
fn native_translation(app: &PhotocraftApp, zoom: f32) -> bool {
    let (Some(t), Some(pv), Some(source)) = (&app.ui.transform, &app.transform_preview, ClipSource::new(app)) else { return false };
    let frame = StyledFrame::new(&pv.textures, super::draw::texture_quad(t, pv), [pv.doc.size.width, pv.doc.size.height], zoom);
    let pixels = frame.budget.pixels(source.pixel_cost_ns(), t.session.dragging());
    let nearest = t.session.interpolation() == super::Interpolation::NearestNeighbor;
    let Some(plan) = StylePlan::new(frame.quad, frame.canvas, frame.zoom, pixels, |scale| source.reach(scale)) else { return false };
    plan.scale == 1.
        && PreviewTextures::choose(plan.scale as f32, frame.quad_scale, nearest).level == 0
        && pv.texture_frame.is_none()
        && pv.texture_rect.is_none()
        && t.placed.is_none()
        && pv.doc.layer(source.layer.id).and_then(|l| l.surface()).is_some_and(|s| s.format() == PixelFormat::RGBA8)
        && pv.textures.level_image(0).is_some_and(|(image, uv)| uv == [1., 1.] && image.size == [pv.doc.size.width as usize, pv.doc.size.height as usize])
}

/// A stationary pixel mask and a linked soft path can share the original
/// document grid on integer moves. Switch the source only on entry/exit:
/// all intervening offsets reuse the same unmasked texels, adjusted unless
/// a destination stack takes over, which keeps those texels bare instead.
fn place_feather(app: &mut PhotocraftApp, zoom: f32) {
    use craft::imaging::ui::transform_preview::{StyledBudget, StyledPreview};
    let (Some(t), Some(pv)) = (&app.ui.transform, &app.transform_preview) else { return };
    let Some(c) = pv.clip.as_ref().filter(|c| c.group.is_none() && c.separate_masks() && c.after.is_none()) else { return };
    if !c.base_masks.vector.as_ref().is_some_and(|v| v.feather > 0.) {
        return;
    }
    let Some(st) = app.session.active().filter(|s| s.doc.id == pv.doc.id) else { return };
    let at = t.session.quad()[0];
    let placed = (at.x != 0. || at.y != 0.)
        && st.doc.layer(LayerId(t.layer)).is_some_and(|l| !effects::has_effects(l))
        && t.session.warp().is_none()
        && t.content_aware.is_none()
        && c.frame.size().area() <= StyledBudget::MIN_PIXELS as u64
        && native_grid(t, pv)
        && native_translation(app, zoom);
    if placed == c.placed_feather {
        return;
    }
    let id = LayerId(t.layer);
    let Some(moving) = pv.doc.layer(id) else { return };
    // Check the live layers before building the stack: after_clip resolves
    // soft groups into U16 masks and clears their vector mask, so soft_group
    // cannot be tested on the prepared copies. Accept only one lightweight
    // soft group with unmasked direct adjustment children, plus unmasked
    // root adjustments, all resolved on the original grid.
    let eligible = placed
        && pv.follow.as_ref().is_some_and(|f| f.revision == st.revision)
        && c.placed_shape(&st.doc, id);
    let stack = eligible.then(|| StyledStack::new(&st.doc, id)).filter(|s| {
        s.layers.iter().zip(&s.original).any(|(l, &original)| original && matches!(l.content, LayerContent::Group(_)))
            && s.layers.iter().zip(&s.original).all(|(l, &original)| {
                if original {
                    matches!(l.content, LayerContent::Group(_))
                        && l.mask.as_ref().is_some_and(|m| m.surface.format() == photocraft_rgb8::masks::cache::FORMAT)
                        && l.vector_mask.is_none()
                } else {
                    matches!(l.content, LayerContent::Adjustment(_)) && l.mask.is_none() && l.vector_mask.is_none()
                }
            })
            && s.layers.iter().all(|l| l.children().into_iter().flatten().all(|c| c.mask.is_none() && c.vector_mask.is_none()))
    });
    // Charge the candidate's own cost once, before the stack is attached:
    // the existing ClipSource has not seen it yet. Use the un-clamped drag
    // budget against the whole canvas grown by both content borders, not
    // the currently translated crop, so moving back cannot exceed it.
    let affordable = stack.as_ref().is_some_and(|s| {
        let (Some(t), Some(pv), Some(source)) = (&app.ui.transform, &app.transform_preview, ClipSource::new(app)) else { return false };
        let frame = StyledFrame::new(&pv.textures, super::draw::texture_quad(t, pv), [pv.doc.size.width, pv.doc.size.height], zoom);
        let cost = source.pixel_cost_ns() + s.cost;
        let pixels = frame.budget.drag_ms * 1.0e6 / (cost + frame.budget.resample_ns);
        let edge = 4.0 * f64::from(source.reach(1.).max(0));
        let whole = (f64::from(frame.canvas[0]) + edge) * (f64::from(frame.canvas[1]) + edge);
        let Some(plan) = StylePlan::new(frame.quad, frame.canvas, frame.zoom, pixels, |scale| source.reach(scale)) else { return false };
        plan.scale == 1. && whole <= pixels
    });
    let stack = stack.filter(|_| affordable);
    let source = if placed { super::preview::MovingSource::Unmasked(&moving.content) } else { super::preview::MovingSource::ClipBase(&moving.content) };
    // Skip the source adjustment only when the destination stack took over.
    // Otherwise the original placed source and its baked adjustments stand.
    let bare = !c.carries_adjustments() || (placed && stack.is_some());
    let (image, uv) = super::preview::moving_preview_image(&st.doc, id, None, c.frame, c.max_side, bare, source);
    let Some(pv) = app.transform_preview.as_mut() else { return };
    let Some(c) = pv.clip.as_mut() else { return };
    c.placed_feather = placed;
    c.placed_after = stack;
    c.placed_shaped = placed && eligible;
    pv.textures = PreviewTextures::new(&mut app.texture_serials, format!("transform-{}", pv.session), PreviewPixels::new(image, uv));
    pv.styled = Some(StyledPreview::new(format!("transform-{}-styled", pv.session)));
}

/// Keep the adjusted source at rest and during native integer moves.
/// Reduced plans still use the framework's original mip and interpolation.
pub(super) fn prepare_translation(app: &mut PhotocraftApp, zoom: f32) {
    use craft::imaging::ui::transform_preview::{StyledBudget, StyledPreview};
    // A session that has not followed its document cannot use a placed
    // destination stack or read the moving texture into an active Warp;
    // let the ordinary follow rebuild the source before either pass uses it.
    if app.transform_preview.as_ref().is_some_and(|pv| {
        pv.clip.as_ref().is_some_and(|c| {
            c.placed_feather || app.ui.transform.as_ref().is_some_and(|t| t.session.warp().is_some())
        }) && app.session.active().is_some_and(|st| st.doc.id == pv.doc.id && pv.follow.as_ref().is_some_and(|f| f.revision != st.revision))
    }) {
        super::follow_edits(app);
    }
    place_feather(app, zoom);
    let (Some(t), Some(pv)) = (&app.ui.transform, app.transform_preview.as_mut()) else { return };
    let Some(clip) = pv.clip.as_mut().filter(|c| c.can_translate) else { return };
    let quad = t.session.quad();
    let initial = craft::behavior::geometry::BoxState::from_rect(t.session.rect()).quad;
    let offset = quad[0] - initial[0];
    let translated = t.session.warp().is_none()
        && t.content_aware.is_none()
        && !t.selection
        && t.target.is_none()
        && (offset.x != 0. || offset.y != 0.)
        && offset.x.fract() == 0.
        && offset.y.fract() == 0.
        && initial.map(|p| p + offset) == quad;
    let was_translated = clip.after.is_some();
    if !translated && !was_translated {
        return;
    }
    let Some(st) = app.session.active().filter(|s| s.doc.id == pv.doc.id) else { return };
    let id = LayerId(t.layer);
    if translated && !was_translated {
        clip.after = Some(StyledStack::new(&st.doc, id));
    }
    // Keeping the adjusted texture current can re-render the entire
    // original frame on a mask edit or a mip switch. Limit that work
    // to the smallest styled budget, regardless of the visible crop.
    // Larger frames stay bare throughout the translation.
    let direct = translated && clip.frame.size().area() <= StyledBudget::MIN_PIXELS as u64 && native_translation(app, zoom);
    let Some(pv) = app.transform_preview.as_mut() else { return };
    let Some(clip) = pv.clip.as_mut() else { return };
    if translated == was_translated && direct == clip.direct {
        return;
    }
    let followed = pv.follow.as_ref().is_some_and(|f| f.revision == st.revision);
    let Some(moving) = pv.doc.layer(id) else { return };
    let bare = translated && !direct;
    if bare != (was_translated && !clip.direct) {
        // Leaving a bare translation, level zero came from this session's
        // held raster. Reapply the current adjustments to those exact
        // texels without first allocating and filling a second input.
        // The canvas follows edits after this pass: an unsynced session
        // may have added masks the held texels have not sampled yet, so
        // only the followed session's level zero is still their source.
        let reused = if !bare
            && followed
            && pv.texture_rect.is_none()
            && pv.texture_frame.is_none()
            && pv.other_texels.is_none()
            && moving.mask.is_none()
            && moving.vector_mask.is_none()
            && moving.surface().is_some_and(|s| s.format() == PixelFormat::RGBA8)
            && let Some((image, uv)) = pv.textures.level_image(0)
            && uv == [1., 1.]
            && image.size == [clip.frame.width() as usize, clip.frame.height() as usize]
        {
            super::preview::adjusted(&st.doc, id, clip.frame, &image, None).map(|pixels| (pixels, uv))
        } else {
            None
        };
        let (image, uv) = reused.unwrap_or_else(|| {
            let source = super::preview::MovingSource::Held(&moving.content, None);
            super::preview::moving_preview_image(&st.doc, id, None, clip.frame, clip.max_side, bare, source)
        });
        pv.textures = PreviewTextures::new(&mut app.texture_serials, format!("transform-{}", pv.session), PreviewPixels::new(image, uv));
    }
    clip.direct = direct;
    if !translated {
        clip.after = None;
    }
    pv.styled = translated.then(|| StyledPreview::new(format!("transform-{}-styled", pv.session)));
}

/// A mesh has no styled pass. Compose the held base for its UVs, sampling
/// stationary masks at the document positions those UVs map to. Keep the
/// box's unconditioned texture intact across mode changes and undo.
struct MeshBase {
    revision: u64,
    warp: Warp,
    dragging: bool,
    reduced: bool,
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

// Below actual size the styled pass can reduce the adjustment before
// it sees document coordinates. An unchanged integer translation has
// one native texel per target pixel. Keep that grid if it still fits
// the mesh budget and let the canvas filter the final colours.
fn translated_grid(app: &PhotocraftApp, source: &ClipSource<'_>, warp: &Warp) -> Option<Rect> {
    let (t, pv) = (app.ui.transform.as_ref()?, app.transform_preview.as_ref()?);
    let [[x, y], _, [r, b], _] = t.quad_array();
    if x.fract() != 0. || y.fract() != 0. || r - x != warp.bounds[2] - warp.bounds[0] || b - y != warp.bounds[3] - warp.bounds[1] {
        return None;
    }
    let area = Rect::new(x as i32, y as i32, r as i32, b as i32);
    if area.intersect(&source.doc.bounds()).is_empty() {
        return None;
    }
    let (image, uv) = pv.textures.level_image(0)?;
    let frame = StyledFrame::new(&pv.textures, super::draw::texture_quad(t, pv), [pv.doc.size.width, pv.doc.size.height], 1.);
    let budget = frame.budget.pixels(source.pixel_cost_ns(), t.session.dragging()) as usize;
    (uv == [1., 1.] && image.size == [area.width() as usize, area.height() as usize] && image.pixels.len() <= budget).then_some(area)
}

/// A rigid half turn of the whole document can use the box's destination
/// pass too: both axes are `K - x`/`K - y` at the original 1:1 size. Only
/// the four corners use a scale-dependent epsilon; the warp and the plan
/// keep their real, unrounded values.
fn half_turn_grid(app: &PhotocraftApp, source: &ClipSource<'_>, warp: &Warp) -> bool {
    use craft::imaging::ui::transform_preview::StyledBudget;
    let (Some(t), Some(pv)) = (&app.ui.transform, &app.transform_preview) else { return false };
    let [w, h] = [pv.doc.size.width, pv.doc.size.height];
    let (wf, hf) = (f64::from(w), f64::from(h));
    let [a, b, c, d] = t.quad_array();
    // Only the qualification's expected K is rounded; the real corners and
    // mapping stay unrounded.
    let kx = a[0].round();
    let ky = a[1].round();
    let tol = 16. * f64::EPSILON * wf.max(hf);
    let corner = |p: [f64; 2], x: f64, y: f64| (p[0] - x).abs() <= tol && (p[1] - y).abs() <= tol;
    // Cheap geometry first: both axes reversed, all four corners, full-size
    // 1:1, no single-axis reflection, skew or scale.
    if t.rect_array() != [0., 0., wf, hf]
        || !corner(a, kx, ky)
        || !corner(b, kx - wf, ky)
        || !corner(c, kx - wf, ky - hf)
        || !corner(d, kx, ky - hf)
        || warp.is_identity()
        || *warp != super::begin::box_warp(t.rect_array(), t.quad_array())
        || pv.texture_frame.is_some()
        || pv.texture_rect.is_some()
        || t.placed.is_some()
        || pv.several.is_some()
        || pv.unwarped.is_some()
        || pv.lifted_adjustments.is_some()
        || pv.content_aware.is_some()
        || !pv.doc.layer(source.layer.id).and_then(|l| l.surface()).is_some_and(|s| s.format() == PixelFormat::RGBA8)
    {
        return false;
    }
    let (image, uv) = match pv.textures.level_image(0) {
        Some(pair) => pair,
        None => return false,
    };
    if uv != [1., 1.] || image.size != [w as usize, h as usize] {
        return false;
    }
    let frame = StyledFrame::new(&pv.textures, super::draw::texture_quad(t, pv), [w, h], 1.);
    if frame.quad != t.session.quad() {
        return false;
    }
    let pixels = frame.budget.pixels(source.pixel_cost_ns(), true);
    let Some(plan) = StylePlan::new(frame.quad, frame.canvas, frame.zoom, pixels, |scale| source.reach(scale)) else { return false };
    let content = f64::from(plan.content.width()) * f64::from(plan.content.height());
    let l0 = image.pixels.len() as f64;
    plan.scale == 1. && content <= l0 + StyledBudget::MIN_PIXELS && l0 <= pixels
}

pub(super) fn prepare_mesh(app: &mut PhotocraftApp, zoom: f64) {
    let Some(pv) = app.transform_preview.as_ref() else { return };
    let Some(clip) = pv.clip.as_ref() else { return };
    let dragging = app.ui.transform.as_ref().is_some_and(|t| t.session.dragging());
    let warp = app.ui.transform.as_ref().and_then(|t| t.session.warp()).map(|w| &w.warp);
    if warp.is_none() && clip.mesh_base.is_none() {
        return;
    }
    let pixels = if let Some((warp, source)) = warp.zip(ClipSource::new(app)).filter(|(_, s)| s.after.is_some() || s.stationary) {
        let reduced = zoom < 1.;
        if clip.mesh_base.as_ref().is_some_and(|old| old.revision == source.revision && old.warp == *warp && old.dragging == dragging && old.reduced == reduced)
        {
            return;
        }
        let boxed = pv.styled.is_some()
            && app.ui.transform.as_ref().is_some_and(|t| follows_box(t, warp) || (!reduced && half_turn_grid(app, &source, warp)));
        // The native mesh of an offset frame still starts at UV zero.
        // Preserve the document origin of the styled run without
        // replacing its mesh or moving an edited control point.
        let on_grid = (warp.bounds[0] != 0. || warp.bounds[1] != 0. || source.translated)
            && warp.is_identity()
            && !source.clip.plain_run(source.doc)
            && app.ui.transform.as_ref().is_some_and(|t| *warp == super::begin::box_warp(t.rect_array(), t.quad_array()));
        let grid = if (boxed && reduced) || on_grid { translated_grid(app, &source, warp) } else { None };
        // A visible clipping member has its own sampling map.
        if !source.clip.empty_over_base(source.doc) {
            None
        } else if boxed && grid.is_none() {
            // A document mask can split an enlarged texel. A position-
            // dependent blend also needs the document's origin. Use the
            // very same budgeted draw as the box until the mesh changes.
            Some((source.revision, warp.clone(), None))
        } else {
            source.mesh_pixels(app, warp, grid).map(|p| (source.revision, warp.clone(), Some(p)))
        }
    } else {
        None
    };
    let session = pv.session;
    if let Some(clip) = app.transform_preview.as_mut().and_then(|pv| pv.clip.as_mut()) {
        clip.mesh_base = pixels.map(|(revision, warp, p)| {
            let texture = p.map(|p| PreviewTextures::new(&mut app.texture_serials, format!("transform-{session}-mesh"), p));
            Box::new(MeshBase { revision, warp, dragging, reduced: zoom < 1., texture })
        });
    }
}

impl ClipSource<'_> {
    fn mesh_pixels(&self, app: &PhotocraftApp, warp: &Warp, grid: Option<Rect>) -> Option<PreviewPixels> {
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
        let area = grid.unwrap_or_else(|| Rect::from_xywh(0, 0, width as u32, height as u32));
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
            s.write_region(Rect::from_xywh(area.x0, area.y0 + y as i32, width as u32, 1), &row);
        }
        let result = self.draw_group(work, area, area, scale, grid.is_none().then_some((warp, sy)));
        Some(PreviewPixels::new(result, uv))
    }
}

const WINDOW_LIMIT: u64 = (photocraft_geom::TILE_SIZE as u64).pow(2);

fn hard_support(vector: &VectorMask, layer: &Layer, canvas: Rect, compiled: &photocraft_vector::CompiledVectorMask) -> Rect {
    use photocraft_vector::feather;
    // Support is chosen before the compositor rounds the product to
    // U16. Even an exterior that rounds to zero can expose painted
    // tiles. Sample the same far cell as build_mask_within.
    let mut support = feather::path_area(&vector.path, 0.);
    if let Some(m) = layer.mask.as_ref().filter(|m| m.enabled) {
        let far = Rect::from_xywh(canvas.x0.saturating_sub(1_000_000), canvas.y0.saturating_sub(1_000_000), 1, 1);
        if compiled.render_sequential(far).first().is_some_and(|&v| v > 0.) {
            support = support.union(&feather::grow(m.surface.content_bounds(), 0.));
        }
    }
    support.intersect(&canvas)
}

// Match the horizontal block origin in build_blocks. A zero-halo
// landscape band can span only part of the width. Keep the compositor
// fallback if a square block might be required.
fn hard_stride(support: Rect, limit: u64) -> Option<u32> {
    let samples = photocraft_rgb8::masks::MAX_MASK_WORKING_BYTES / (3 * std::mem::size_of::<f32>() as u64);
    let (width, height) = (u64::from(support.width()), u64::from(support.height()));
    let stride = if width <= height { width } else { width.min(samples / height.max(1)) }.max(1);
    (stride <= limit && width.min(height) <= limit && width.min(height) * 64 <= samples).then_some(stride as u32)
}

// The original block spans the narrow side for every supported canvas.
// Keep its path rather than pinning an entire U16 surface in each stack.
pub(super) fn defer_hard_mask(layer: &Layer, canvas: Rect) -> bool {
    let Some(vector) = layer.vector_mask.as_ref().filter(|v| v.enabled && v.feather == 0.) else { return false };
    if layer.mask.as_ref().is_some_and(|m| m.enabled && m.feather != 0.) {
        return false;
    }
    if canvas.width() <= photocraft_format::MAX_CANVAS_SIDE {
        return true;
    }
    let compiled = photocraft_vector::CompiledVectorMask::new(vector);
    hard_stride(hard_support(vector, layer, canvas, &compiled), WINDOW_LIMIT).is_some()
}

// For a single integer rectangle the scanline changes only by whole
// pixels at both edges. Starting partway along it preserves the sum.
// Even a fractional rectangle can leave a rounding residue at the far edge.
fn integral_rectangle(path: &photocraft_doc::Path) -> bool {
    let [sub] = path.subpaths.as_slice() else { return false };
    sub.knots.iter().all(|k| k.anchor.x.fract() == 0. && k.anchor.y.fract() == 0.) && photocraft_rgb8::rectangles::Rectangles::new(path).is_some()
}

/// A hard vector has no halo. Keep the original document's outside value,
/// including inversion and both densities, by asking the compositor for
/// its default at that same origin with no pixels to materialise.
fn hard_at_destination(layer: &mut Layer, canvas: Rect, shown: Rect, sample: &impl Fn(i32, i32) -> (i32, i32)) -> LayerMask {
    use photocraft_vector::CompiledVectorMask;
    let mut dest = LayerMask::reveal_all();
    let origin = Rect::from_xywh(canvas.x0, canvas.y0, 0, 0);
    let outside = photocraft_compose::masks::combined_mask(layer, origin).map_or(1., |s| s.sample_channel(canvas.x0, canvas.y0, 0));
    let Some(vector) = layer.vector_mask.as_ref() else { return dest };
    let compiled = CompiledVectorMask::new(vector);
    let support = hard_support(vector, layer, canvas, &compiled);
    let ordinary = hard_stride(support, WINDOW_LIMIT);
    let Some(stride) = ordinary.or_else(|| hard_stride(support, u64::from(photocraft_format::MAX_CANVAS_SIDE))) else {
        if let Some(surface) = photocraft_compose::masks::combined_mask(layer, canvas) {
            return surface_at_destination(&LayerMask { surface, ..LayerMask::reveal_all() }, shown, sample);
        }
        return dest;
    };
    let shorten = ordinary.is_none() && integral_rectangle(&vector.path);
    let mut sites = Vec::new();
    let mut values = Vec::new();
    hard_batches(shown, ordinary.is_none(), |dst| {
        sites.clear();
        values.clear();
        for y in dst.y0..dst.y1 {
            for x in dst.x0..dst.x1 {
                let (u, v) = sample(x, y);
                if support.contains(u, v) {
                    let left = u - (u.abs_diff(support.x0) % stride) as i32;
                    // Each destination batch has at most TILE_SIZE² entries.
                    sites.push((left, v, u, values.len() as u32));
                }
                values.push(1. - (1. - outside));
            }
        }
        hard_windows(&mut sites, WINDOW_LIMIT, shorten, |area, read| {
            let Some(data) = photocraft_rgb8::masks::sample(layer, area, None, |_| compiled.render_sequential(area)) else { return };
            for &(_, y, x, index) in read {
                let i = (y - area.y0) as usize * area.width() as usize + (x - area.x0) as usize;
                // combined_mask encodes the product once, before the
                // preview samples the resulting channel at unit density.
                let mut bytes = [0; 2];
                let format = photocraft_color::SampleType::U16;
                photocraft_color::write_sample(&mut bytes, format, 0, data[i]);
                values[index as usize] = 1. - (1. - photocraft_color::read_sample(&bytes, format, 0));
            }
            // sample borrows a buffer only when reading the pixel mask.
            // A vector-only result is the rasterizer's own allocation.
            if layer.mask.is_some() {
                photocraft_raster::scratch::give(data);
            }
        });
        dest.surface.write_region(dst, &values);
    });
    dest
}

// For exceptionally wide source prefixes, span adjacent destination
// tiles in one bounded strip so a row is not restarted at every tile.
// Ordinary masks keep the original tile traversal.
fn hard_batches(shown: Rect, wide: bool, mut visit: impl FnMut(Rect)) {
    if !wide {
        for tile in shown.tiles() {
            visit(tile.rect().intersect(&shown));
        }
        return;
    }
    let width = shown.width().clamp(1, WINDOW_LIMIT as u32);
    let rows = (WINDOW_LIMIT as u32) / width;
    for y in (shown.y0..shown.y1).step_by(rows as usize) {
        for x in (shown.x0..shown.x1).step_by(width as usize) {
            visit(Rect::new(x, y, x.saturating_add(width as i32).min(shown.x1), y.saturating_add(rows as i32).min(shown.y1)));
        }
    }
}

// Block left, source row, source column and original destination index.
type MaskSite = (i32, i32, i32, u32);

/// A warp can visit the same source row in many separate runs. Scan
/// each prefix once per batch. Starting a window filters every edge
/// above its top, even finished ones, so pack adjacent rows together.
/// Allow up to two cells of padding per requested prefix cell while
/// a band's widths grow and shrink. Bound the right padding of each
/// row as well: even one short row may have many long slanted edges.
fn hard_windows(sites: &mut [MaskSite], limit: u64, shorten: bool, mut read: impl FnMut(Rect, &[MaskSite])) {
    sites.sort_unstable();
    // Keep each strict band intact. Only a change of block or row, the
    // hard area limit, or a width jump beyond three narrowest rows ends
    // a candidate. An illegal union can become legal again later, so
    // remember its most recent legal prefix; the unresolved tail gets
    // one more pass of the same conditions, then strict bands only.
    candidate_windows(sites, limit, shorten, &mut read);
}

fn candidate_windows(sites: &[MaskSite], limit: u64, shorten: bool, read: &mut impl FnMut(Rect, &[MaskSite])) {
    let mut all = Join::empty();
    let mut tail = Join::empty();
    let (mut start, mut cut, mut end) = (0usize, 0usize, 0usize);
    let mut legal: Option<Rect> = None;
    // `all` accumulates the whole candidate; `tail` accumulates only the
    // bands after the most recent legal prefix. Both need constant space.
    hard_bands(sites, limit, shorten, |band, shortest, band_required, rows| {
        let split = all.split(&band, shortest, limit);
        if split {
            if let Some(area) = legal {
                read(area, &sites[start..cut]);
            }
            flush_tail(&sites[cut..end], tail, limit, shorten, read);
            start = end;
            cut = start;
            all = Join::empty();
            tail = Join::empty();
            legal = None;
        }
        all.add(band, shortest, band_required);
        end += rows.len();
        if all.legal() {
            legal = Some(all.area);
            cut = end;
            tail = Join::empty();
        } else {
            tail.add(band, shortest, band_required);
        }
    });
    if let Some(area) = legal {
        read(area, &sites[start..cut]);
    }
    flush_tail(&sites[cut..end], tail, limit, shorten, read);
}

/// Area, required cells, narrowest row and band count of a candidate.
#[derive(Clone, Copy)]
struct Join {
    area: Rect,
    required: u64,
    narrowest: u32,
    bands: u64,
}

impl Join {
    fn empty() -> Self {
        Self { area: Rect::EMPTY, required: 0, narrowest: u32::MAX, bands: 0 }
    }

    /// Whether `band` must start a new candidate.
    fn split(&self, band: &Rect, shortest: u32, limit: u64) -> bool {
        if self.area.is_empty() {
            return false;
        }
        let joined = self.area.union(band);
        let narrowest = self.narrowest.min(shortest);
        self.area.x0 != band.x0
            || self.area.y1 != band.y0
            || joined.size().area() > limit
            // A narrow-row minimum joins the shortest alternating prefixes;
            // ordinary rows keep the original three-width breakpoint.
            || joined.width() > narrowest.saturating_mul(3).max(4)
    }

    fn add(&mut self, band: Rect, shortest: u32, required: u64) {
        self.narrowest = self.narrowest.min(shortest);
        self.area = self.area.union(&band);
        self.required += required;
        self.bands += 1;
    }

    /// The same two extra cells per required cell as the strict bands,
    /// plus the narrowest-row and K² padding bounds that keep the edge
    /// work linear.
    fn legal(&self) -> bool {
        let area = self.area.size().area();
        area <= 3 * self.required
            && self.area.width() - self.narrowest <= self.area.height()
            && (self.bands == 1 || area - self.required <= self.bands * self.bands)
    }
}

// The tail is one continuous, bounded candidate. Read it whole when its
// accumulated bounds are legal; otherwise read its strict bands once.
fn flush_tail(sites: &[MaskSite], tail: Join, limit: u64, shorten: bool, read: &mut impl FnMut(Rect, &[MaskSite])) {
    if tail.area.is_empty() {
        return;
    }
    if tail.legal() {
        read(tail.area, sites);
    } else {
        hard_bands(sites, limit, shorten, |rect, _, _, rows| read(rect, rows));
    }
}

fn hard_bands(sites: &[MaskSite], limit: u64, shorten: bool, mut visit: impl FnMut(Rect, u32, u64, &[MaskSite])) {
    let (mut start, mut end) = (0, 0);
    let mut area = Rect::EMPTY;
    let mut required = 0;
    let mut narrowest = u32::MAX;
    for row in sites.chunk_by(|a, b| a.0 == b.0 && a.1 == b.1) {
        let Some(&(left, y, x, _)) = row.last() else { continue };
        let left = if shorten { row[0].2 } else { left };
        let prefix = Rect::new(left, y, x + 1, y + 1);
        let joined = area.union(&prefix);
        let work = required + u64::from(prefix.width());
        let spread = joined.width().saturating_sub(narrowest.min(prefix.width()));
        // A single original-block prefix may exceed the tile limit.
        // It always stands alone and stops at the last requested column.
        if !area.is_empty() && (area.x0 != left || area.y1 != y || spread > joined.height() || joined.size().area() > limit.min(3 * work)) {
            visit(area, narrowest, required, &sites[start..end]);
            start = end;
            area = Rect::EMPTY;
            required = 0;
            narrowest = u32::MAX;
        }
        narrowest = narrowest.min(prefix.width());
        area = area.union(&prefix);
        required += u64::from(prefix.width());
        end += row.len();
    }
    if start != end {
        visit(area, narrowest, required, &sites[start..end]);
    }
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

/// On the original grid, a layer's own unfeathered GRAY8 pixel mask needs
/// no resampling; resolved U16 coverage, deferred vectors and every
/// descendant keep the ordinary destination path.
fn on_original_grid(layer: &mut Layer, shown: Rect, canvas: Rect, sample: &impl Fn(i32, i32) -> (i32, i32)) {
    let native_pixel_mask = layer.mask.as_ref().is_some_and(|m| m.surface.format() == PixelFormat::GRAY8 && m.feather == 0.)
        && layer.vector_mask.is_none();
    if !native_pixel_mask {
        at_destination(layer, shown, canvas, sample);
        return;
    }
    for child in layer.children_mut().into_iter().flatten() {
        at_destination(child, shown, canvas, sample);
    }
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
    fn the_hard_window_limit_applies_to_the_original_prefix() {
        // Small logical limits exercise both sides without allocating a
        // large canvas. A wide canvas alone need not force a full mask.
        let canvas = Rect::new(0, 0, 33, 15);
        for right in [8., 33.] {
            let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (right, 0.), (right, 15.), (0., 15.)])]);
            let vector = VectorMask::new(path);
            let layer = Layer::raster("base", PixelFormat::RGBA8);
            let support = hard_support(&vector, &layer, canvas, &photocraft_vector::CompiledVectorMask::new(&vector));
            assert!(hard_stride(support, 33).is_some());
            assert_eq!(hard_stride(support, 32).is_some(), right < 32.);
        }
    }

    #[test]
    fn wide_prefixes_only_read_requested_rows_and_share_destination_tiles() {
        // Index arithmetic only. No vector surface is allocated.
        let start = photocraft_geom::TILE_SIZE as i32;
        let shown = Rect::new(start - 4, 1, start + 4, 9);
        let mut batches = Vec::new();
        hard_batches(shown, true, |r| batches.push(r));
        assert_eq!(batches, vec![shown]);
        let mut sites = vec![(0, 2, 6, 0), (0, 3, 34, 1), (0, 3, 31, 2), (0, 4, 3, 3)];
        let mut windows = Vec::new();
        hard_windows(&mut sites, 32, false, |rect, _| windows.push(rect));
        assert_eq!(windows, vec![Rect::new(0, 2, 7, 3), Rect::new(0, 3, 35, 4), Rect::new(0, 4, 4, 5)]);
    }

    #[test]
    fn only_integer_rectangles_can_skip_a_wide_scanline_prefix() {
        use photocraft_vector::CompiledVectorMask;
        let rect = |l, r, h| Path::new(vec![Subpath::polygon(&[(l, 0.), (r, 0.), (r, h), (l, h)])]);
        let narrow = rect(0.1, 1.5, 2.);
        assert!(!integral_rectangle(&narrow));
        let vm = CompiledVectorMask::new(&VectorMask::new(narrow));
        let full = vm.render_sequential(Rect::new(0, 0, 2, 2));
        let cut = vm.render_sequential(Rect::new(1, 0, 2, 2));
        assert_ne!(full[1], cut[0]);
        for (x0, x1) in [(1., 32.), (0.2, 32.625)] {
            let mut path = rect(x0, x1, 9.);
            for inverted in [false, true] {
                path.inverted = inverted;
                let skip = integral_rectangle(&path);
                assert_eq!(skip, !inverted && x0.fract() == 0.);
                for pixel in [false, true] {
                    let mut l = Layer::raster("", PixelFormat::RGBA8);
                    l.vector_mask = Some(VectorMask { density: 0.73, ..VectorMask::new(path.clone()) });
                    if pixel {
                        let mut m = LayerMask { density: 0.62, ..LayerMask::reveal_all() };
                        m.surface.fill_rect(Rect::new(29, 1, 32, 6), &[0.34]);
                        l.mask = Some(m);
                    }
                    let expected = photocraft_compose::masks::combined_mask(&l, Rect::new(0, 0, 33, 9)).unwrap();
                    let vm = CompiledVectorMask::new(l.vector_mask.as_ref().unwrap());
                    let mut sites = (0..8).flat_map(|y| (30..33).rev().map(move |x| (0, y, x, 0))).collect::<Vec<_>>();
                    let mut count = 0;
                    hard_windows(&mut sites, 32, skip, |area, row| {
                        assert_eq!(area.x0, if skip { 30 } else { 0 });
                        let data = photocraft_rgb8::masks::sample(&l, area, None, |_| vm.render_sequential(area)).unwrap();
                        for &(_, y, x, _) in row {
                            let at = ((y - area.y0) as usize) * area.width() as usize + (x - area.x0) as usize;
                            let mut bytes = [0; 2];
                            photocraft_color::write_sample(&mut bytes, photocraft_color::SampleType::U16, 0, data[at]);
                            assert_eq!(photocraft_color::read_sample(&bytes, photocraft_color::SampleType::U16, 0), expected.sample_channel(x, y, 0));
                            count += 1;
                        }
                        if pixel {
                            photocraft_raster::scratch::give(data);
                        }
                    });
                    assert_eq!(count, sites.len());
                }
            }
        }
    }

    #[test]
    fn joining_short_prefixes_preserves_wide_bands_and_narrow_tails() {
        let mut stepped = vec![30; 8];
        stepped.extend([8; 8]);
        stepped.extend([7, 2].repeat(200));
        let falling = [vec![256; 128], vec![1; 128]].concat();
        for widths in [stepped, falling] {
            let mut sites = widths.iter().enumerate().map(|(y, &w)| (0, y as i32, w - 1, y as u32)).collect::<Vec<_>>();
            let mut windows = Vec::new();
            hard_windows(&mut sites, WINDOW_LIMIT, false, |area, rows| {
                assert!(rows.iter().all(|&(_, y, x, _)| area.contains(x, y)));
                windows.push(area);
            });
            assert_eq!(windows.len(), 2);
            let split = widths.iter().take_while(|&&w| w == widths[0]).count();
            assert_eq!(windows[0].height() as usize, split);
            assert_eq!(windows[1].width() as i32, widths[split]);
        }
    }

    #[test]
    fn adjacent_alternating_prefixes_share_edge_setup() {
        for reverse in [false, true] {
            let mut sites = Vec::new();
            for start in [0, 20] {
                for y in 1..33 {
                    let w = if (y % 2 == 0) == reverse { 2 } else { 5 };
                    sites.push((start, y, start + w - 1, sites.len() as u32));
                }
            }
            let mut windows = Vec::new();
            hard_windows(&mut sites, 256, false, |area, rows| {
                assert!(rows.iter().all(|&(left, y, x, _)| left == area.x0 && area.contains(x, y) && area.x1 - x - 1 <= area.height() as i32));
                windows.push(area);
            });
            assert_eq!(windows, [Rect::new(0, 1, 5, 33), Rect::new(20, 1, 25, 33)]);
        }
    }

    #[test]
    fn a_short_row_cannot_inherit_the_whole_width_of_a_long_band() {
        for widths in
            [std::iter::repeat_n(500, 28).chain([1]).collect::<Vec<_>>(), std::iter::once(1).chain(std::iter::repeat_n(500, 28)).collect(), [500, 1].repeat(28)]
        {
            let mut sites = widths.iter().enumerate().map(|(y, &w)| (0, y as i32, w - 1, y as u32)).collect::<Vec<_>>();
            let mut visited = 0;
            hard_windows(&mut sites, WINDOW_LIMIT, false, |area, row| {
                assert!(row.iter().all(|&(_, y, x, _)| area.contains(x, y) && area.x1 - (x + 1) <= area.height() as i32));
                visited += row.len();
            });
            assert_eq!(visited, widths.len());
        }
    }

    #[test]
    fn successive_prefixes_share_edge_setup_without_filling_empty_rows() {
        // A skewed warp walks a single source band with varying row ends.
        let mut sites = Vec::new();
        for x in 0..8 {
            for y in 0..8 {
                sites.push((0, x + 8 * y, x, sites.len() as u32));
            }
        }
        let mut scanned = Vec::new();
        let mut covered = 0;
        hard_windows(&mut sites, 512, false, |r, active| {
            assert!(active.iter().all(|&(_, y, x, _)| r.contains(x, y)));
            assert_eq!(r.x0, 0);
            assert!(r.size().area() <= 512);
            covered += active.len();
            scanned.push(r);
        });
        assert_eq!(covered, sites.len());
        assert_eq!(scanned.len(), 1);
        let mut sparse = [(0, 7, 12, 0), (0, 8, 511, 1), (0, 12, 511, 2)];
        hard_windows(&mut sparse, 2048, false, |r, active| {
            assert_eq!(r.height(), 1);
            assert_eq!(r.x1, active[0].2 + 1);
        });
    }

    #[test]
    fn scattered_mask_samples_scan_each_source_prefix_once() {
        // Interleaved source rows, two blocks, repeated sites and gaps.
        let mut sites = Vec::new();
        let mut expected = std::collections::BTreeMap::new();
        for x in (0..24).rev() {
            let left = x / 12 * 12;
            for y in [0, 2, 3, 4, 0, 8] {
                sites.push((left, y, x, sites.len() as u32));
                expected.insert((left, y), x.max(*expected.get(&(left, y)).unwrap_or(&x)));
            }
        }
        let original = sites.clone();
        let mut restored = vec![None; sites.len()];
        hard_windows(&mut sites, 24, false, |area, read| {
            assert!(area.size().area() <= 24);
            for y in area.y0..area.y1 {
                assert_eq!(expected.remove(&(area.x0, y)), Some(area.x1 - 1));
            }
            for &site in read {
                let (_, y, x, i) = site;
                assert!(area.contains(x, y));
                assert!(restored[i as usize].replace(site).is_none());
            }
        });
        assert!(expected.is_empty());
        assert!(restored.into_iter().eq(original.into_iter().map(Some)));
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
    fn widening_bands_keep_a_recent_legal_join_without_restarting_narrow_rows() {
        for widths in [[1, 4].repeat(16), [2, 5].repeat(16), [3, 8].repeat(16), [64, 69].repeat(16)] {
            let mut sites = widths.iter().enumerate().map(|(y, &w)| (0, y as i32, w - 1, y as u32)).collect::<Vec<_>>();
            let mut windows = Vec::new();
            hard_windows(&mut sites, WINDOW_LIMIT, false, |area, rows| {
                assert!(rows.iter().all(|&(_, y, x, _)| area.contains(x, y)));
                windows.push(area);
            });
            assert_eq!(windows, vec![Rect::new(0, 0, widths.iter().copied().max().unwrap(), widths.len() as i32)]);
        }
    }

    #[test]
    fn a_wide_first_row_or_a_wide_tail_keeps_the_narrow_rows_in_one_window() {
        // An illegal union can become legal again after more rows, and a
        // legal prefix can be followed by its own long legal run of bands.
        let alternating = [64, 67].repeat(50);
        for (widths, expected) in [
            (alternating.iter().copied().chain([170]).collect::<Vec<_>>(), vec![Rect::new(0, 0, 67, 100), Rect::new(0, 100, 170, 101)]),
            (std::iter::once(195).chain(alternating.iter().copied()).collect(), vec![Rect::new(0, 0, 195, 1), Rect::new(0, 1, 67, 101)]),
            (std::iter::once(312).chain(std::iter::repeat_n(104, 207)).collect(), vec![Rect::new(0, 0, 312, 1), Rect::new(0, 1, 104, 208)]),
            (std::iter::once(1).chain(alternating.iter().copied()).collect(), vec![Rect::new(0, 0, 1, 1), Rect::new(0, 1, 67, 101)]),
            (
                std::iter::once(195).chain(alternating.iter().copied()).chain([205]).collect(),
                vec![Rect::new(0, 0, 195, 1), Rect::new(0, 1, 67, 101), Rect::new(0, 101, 205, 102)],
            ),
            (
                alternating.iter().copied().chain([195]).chain(alternating.iter().copied()).collect(),
                vec![Rect::new(0, 0, 67, 100), Rect::new(0, 100, 195, 101), Rect::new(0, 101, 67, 201)],
            ),
        ] {
            let mut sites = widths.iter().enumerate().map(|(y, &w)| (0, y as i32, w - 1, y as u32)).collect::<Vec<_>>();
            let mut windows = Vec::new();
            hard_windows(&mut sites, WINDOW_LIMIT, false, |area, rows| {
                assert!(area.size().area() <= WINDOW_LIMIT);
                assert!(rows.iter().all(|&(_, y, x, _)| area.contains(x, y)));
                windows.push(area);
            });
            assert_eq!(windows, expected);
        }
    }

    #[test]
    fn a_peak_above_three_widths_still_splits_and_narrow_rows_stay_joined() {
        // The narrow-row minimum joins 1/4 prefixes but must not let a
        // 193-wide peak inherit a whole narrow run's window.
        for (widths, windows, cells) in [
            ([1, 4].repeat(16), vec![Rect::new(0, 0, 4, 32)], 128),
            ([2, 5].repeat(16), vec![Rect::new(0, 0, 5, 32)], 160),
            ([64, 67].repeat(65).into_iter().chain([193]).collect(), vec![Rect::new(0, 0, 67, 130), Rect::new(0, 130, 193, 131)], 8903),
            (
                [64, 67].repeat(50).into_iter().chain([193]).chain([64, 67].repeat(50)).collect(),
                vec![Rect::new(0, 0, 67, 100), Rect::new(0, 100, 193, 101), Rect::new(0, 101, 67, 201)],
                13593,
            ),
        ] {
            let original: Vec<MaskSite> = widths.iter().enumerate().map(|(y, &w)| (0, y as i32, w - 1, y as u32)).collect();
            let mut sites = original.clone();
            let mut restored: Vec<Option<(i32, i32, i32)>> = vec![None; sites.len()];
            let mut seen = Vec::new();
            let mut total = 0u64;
            hard_windows(&mut sites, WINDOW_LIMIT, false, |area, rows| {
                assert!(area.size().area() <= WINDOW_LIMIT);
                total += area.size().area();
                for &(left, y, x, i) in rows {
                    assert!(left == area.x0 && area.contains(x, y));
                    assert!(restored[i as usize].replace((left, y, x)).is_none());
                }
                seen.push(area);
            });
            assert_eq!(seen, windows);
            assert!(total <= cells);
            assert!(restored.into_iter().eq(original.iter().map(|&(left, y, x, _)| Some((left, y, x)))));
        }
    }

    #[test]
    fn multiple_sites_on_one_row_and_a_late_wide_row_share_the_prefix() {
        // Several samples of the same source row form one true prefix.
        let widths = [1, 4].repeat(16).into_iter().chain([32]).collect::<Vec<_>>();
        let original: Vec<MaskSite> = widths
            .iter()
            .enumerate()
            .flat_map(|(y, &w)| (0..w).rev().map(move |x| (0, y as i32, x, 0)))
            .enumerate()
            .map(|(i, (left, y, x, _))| (left, y, x, i as u32))
            .collect();
        let mut sites = original.clone();
        let mut restored: Vec<Option<(i32, i32, i32)>> = vec![None; sites.len()];
        let mut total = 0u64;
        let mut windows = Vec::new();
        hard_windows(&mut sites, WINDOW_LIMIT, false, |area, rows| {
            assert!(area.size().area() <= WINDOW_LIMIT);
            total += area.size().area();
            for &(left, y, x, i) in rows {
                assert!(left == area.x0 && area.contains(x, y));
                assert!(restored[i as usize].replace((left, y, x)).is_none());
            }
            windows.push(area);
        });
        assert_eq!(windows, vec![Rect::new(0, 0, 4, 32), Rect::new(0, 32, 32, 33)]);
        assert!(total <= 160);
        assert!(restored.into_iter().eq(original.iter().map(|&(left, y, x, _)| Some((left, y, x)))));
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
