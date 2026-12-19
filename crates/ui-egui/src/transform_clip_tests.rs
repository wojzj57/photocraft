//! Free Transform keeps a clipping group clipped while the box is open (#6700), through the real
//! session: the clipping mask made by its command, the box opened on either layer and moved, and
//! the composite the canvas draws for the moving layer.

use egui::ColorImage;
use photocraft_doc::LayerId;
use serde_json::json;

use crate::PhotocraftApp;
use craft::imaging::ui::transform_preview::StylePlan;

/// A 200 × 160 document: a 40 × 40 red base at (60, 60) and, clipped to it, a layer of blue over
/// `clip` (x, y, width, height). Returns the base's and the clipped layer's ids.
fn app(clip: [u32; 4]) -> (Box<PhotocraftApp>, LayerId, LayerId) {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.run("file.new", json!({"width": 200, "height": 160, "mode": "rgb", "depth": 8})).unwrap();
    let fill = |app: &mut PhotocraftApp, name: &str, [x, y, w, h]: [u32; 4], color: &str| {
        app.run("layer.new.layer", json!({ "name": name })).unwrap();
        app.run("select.rect", json!({"x": x, "y": y, "width": w, "height": h})).unwrap();
        app.run("edit.fill", json!({ "color": color })).unwrap();
        app.run("select.deselect", json!({})).unwrap();
        active(app)
    };
    let base = fill(&mut app, "base", [60, 60, 40, 40], "#ff0000");
    let clipped = fill(&mut app, "clipped", clip, "#0000ff");
    app.run("layer.createClippingMask", json!({})).unwrap();
    assert!(app.session.active().unwrap().doc.layer(clipped).unwrap().clipped, "the clipping mask is made");
    app.sync_views();
    (app, base, clipped)
}

fn active(app: &PhotocraftApp) -> LayerId {
    app.session.active().unwrap().active_layer.unwrap()
}

fn begin_on(app: &mut PhotocraftApp, id: LayerId) {
    app.run("layer.select", json!({ "layer": id.0 })).unwrap();
    let ctx = app.ctx().clone();
    crate::transform_tool::begin(app, &ctx).unwrap();
}

/// Move the box by `(dx, dy)`.
fn shift(app: &mut PhotocraftApp, dx: f64, dy: f64) {
    app.ui.transform.as_mut().unwrap().edit_box(|b| {
        for p in &mut b.quad {
            p.x += dx;
            p.y += dy;
        }
    });
}

/// What the box draws for the moving layer.
fn composite(app: &PhotocraftApp) -> (ColorImage, StylePlan) {
    crate::transform_tool::styled_composite(app, 1.0).expect("the moving layer is composited with its clipping group")
}

/// The composite at a document point, as unmultiplied `[r, g, b, a]` in 0..=1.
fn at(c: &(ColorImage, StylePlan), x: f64, y: f64) -> [f32; 4] {
    let (image, plan) = c;
    let px = (x * plan.scale).floor() as i32 - plan.shown.x0;
    let py = (y * plan.scale).floor() as i32 - plan.shown.y0;
    if px < 0 || py < 0 || px as usize >= image.size[0] || py as usize >= image.size[1] {
        return [0.0; 4];
    }
    image.pixels[py as usize * image.size[0] + px as usize].to_srgba_unmultiplied().map(|v| f32::from(v) / 255.0)
}

fn is_blue(p: [f32; 4]) -> bool {
    p[3] > 0.99 && p[2] > 0.95 && p[0] < 0.05
}

fn is_red(p: [f32; 4]) -> bool {
    p[3] > 0.99 && p[0] > 0.95 && p[2] < 0.05
}

/// The document under the box at a point, as unmultiplied `[r, g, b, a]`.
fn under(app: &PhotocraftApp, x: i32, y: i32) -> [f32; 4] {
    let doc = &app.transform_preview.as_ref().unwrap().doc;
    photocraft_compose::render(doc, photocraft_geom::Rect::new(x, y, x + 1, y + 1)).px[0]
}

enum MaskAt {
    Target,
    Ancestor,
    Descendant,
    HiddenSibling,
    MovingInside,
}

/// A white shape over black, with the rectangle on the moving layer, one
/// of its ancestors or descendants, or a base under a hidden clipped layer.
fn masked_clip(case: MaskAt) -> (photocraft_doc::Document, LayerId, LayerId) {
    use MaskAt::*;
    use photocraft_doc::{Document, Layer, Path, Subpath, VectorMask};
    use photocraft_geom::Size;
    let mut doc = Document::new("clip", Size::new(32, 24), photocraft_doc::ColorMode::Rgb, photocraft_doc::SampleType::U8);
    let solid = |v| {
        let mut layer = Layer::raster("solid", doc.pixel_format());
        layer.surface_mut().unwrap().fill_rect(doc.bounds(), &[v, v, v, 1.0]);
        layer
    };
    let black = solid(0.0);
    let mut white = if matches!(case, MovingInside) { Layer::group("moving", vec![solid(1.0)]) } else { solid(1.0) };
    let ink = white.id;
    // Moving a raster above a still base exercises the isolated shape
    // of that base, including the mask of its clipped parent.
    let children = if matches!(case, Ancestor) {
        white.clipped = true;
        vec![solid(0.0), white]
    } else {
        vec![white]
    };
    let mut masked = Layer::group("masked", children);
    let (l, t) = (3.5 - 1.0 / 2048.0, 5.5 - 1.0 / 2048.0);
    masked.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(l, t), (28.25, t), (28.25, 20.75), (l, 20.75)])])));
    let mut top = if matches!(case, Descendant) { Layer::group("outer", vec![masked]) } else { masked };
    top.clipped = !matches!(case, HiddenSibling);
    let moving = if matches!(case, Ancestor | MovingInside) { ink } else { top.id };
    let mut toggle = top.id;
    doc.layers.extend([black, top]);
    if matches!(case, HiddenSibling) {
        let mut hidden = Layer::raster("hidden", doc.pixel_format());
        hidden.clipped = true;
        hidden.visible = false;
        toggle = hidden.id;
        doc.layers.push(hidden);
    }
    (doc, moving, toggle)
}

fn open_transform(doc: photocraft_doc::Document, id: LayerId) -> Box<PhotocraftApp> {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.add_document(doc, None);
    app.sync_views();
    begin_on(&mut app, id);
    app
}

/// With an opaque black base and white ink, the moving alpha at identity
/// must equal the white coverage already drawn on the canvas.
#[test]
fn stationary_clipped_transform_preserves_group_edges() {
    use MaskAt::*;
    let mut corners = Vec::new();
    for case in [Target, Ancestor, Descendant, HiddenSibling] {
        let (doc, moving, _) = masked_clip(case);
        let canvas = photocraft_compose::flatten(&doc).to_rgba8();
        let app = open_transform(doc, moving);
        let preview = composite(&app);
        assert_eq!(preview.1.scale, 1.0);
        for (i, rgba) in canvas.pixels.as_chunks::<4>().0.iter().enumerate() {
            let alpha = at(&preview, (i % 32) as f64 + 0.5, (i / 32) as f64 + 0.5)[3];
            assert_eq!((alpha * 255.0).round() as u8, rgba[0], "pixel {i}");
        }
        corners.push(canvas.pixels[4 * (5 * 32 + 3)]);
    }
    assert_ne!(corners[0], corners[2]);
}

fn feathered_window() -> photocraft_doc::VectorMask {
    use photocraft_doc::{Path, Subpath, VectorMask};
    let path = Path::new(vec![Subpath::polygon(&[(-8.0, 0.5), (40.0, 0.5), (40.0, 19.0), (-8.0, 19.0)])]);
    VectorMask { feather: 1.0, ..VectorMask::new(path) }
}

#[test]
fn feathered_clip_keeps_the_shape_of_an_isolated_base() {
    use photocraft_doc::{Document, Layer};
    let mut doc = Document::new("clip", photocraft_geom::Size::new(32, 32), photocraft_doc::ColorMode::Rgb, photocraft_doc::SampleType::U8);
    let solid = |v| {
        let mut layer = Layer::raster("ink", doc.pixel_format());
        layer.surface_mut().unwrap().fill_rect(doc.bounds(), &[v, v, v, 1.0]);
        layer
    };
    let backdrop = solid(0.0);
    let mut base = Layer::group("window", vec![solid(0.0)]);
    base.vector_mask = Some(feathered_window());
    let mut white = solid(1.0);
    white.clipped = true;
    let (stationary, moving) = (base.id, white.id);
    doc.layers.extend([backdrop, base, white]);
    let mut app = open_transform(doc, moving);
    let mut samples = Vec::new();
    for strength in [1.0, 0.5, 1.0] {
        app.run("layer.setProps", json!({"layer": stationary.0, "opacity": strength})).unwrap();
        crate::transform_tool::follow_edits(&mut app);
        let live = &app.session.active().unwrap().doc;
        let canvas = photocraft_compose::flatten(live).to_rgba8();
        let alpha = |a: &PhotocraftApp| (at(&composite(a), 5.5, 0.5)[3] * 255.0).round() as u8;
        samples.push((alpha(&app), alpha(&open_transform((**live).clone(), moving)), canvas.pixels[4 * 5]));
    }
    assert!(samples.iter().all(|(open, fresh, red)| open == fresh && fresh == red), "open, reopened, canvas: {samples:?}");
}

#[test]
fn feathered_clip_refreshes_a_flattened_child_on_parent_edits() {
    use crate::transform_tool::{follow_edits, moving_texel};
    let (mut doc, moving, parent) = masked_clip(MaskAt::MovingInside);
    doc.layer_mut(parent).unwrap().vector_mask = Some(feathered_window());
    let mut app = open_transform(doc, moving);
    let mut samples = Vec::new();
    for (cmd, args) in [
        ("layer.releaseClippingMask", json!({"layer": parent.0})),
        ("layer.setProps", json!({"layer": parent.0, "opacity": 0.5})),
        ("layer.setProps", json!({"layer": parent.0, "opacity": 0.25})),
        ("layer.setProps", json!({"layer": parent.0, "opacity": 1.0})),
        ("layer.createClippingMask", json!({"layer": parent.0})),
    ] {
        app.run(cmd, args).unwrap();
        follow_edits(&mut app);
        let live = &app.session.active().unwrap().doc;
        let canvas = photocraft_compose::flatten(live).to_rgba8();
        let alpha = |a: &PhotocraftApp| moving_texel(a, [6, 0]).0.unwrap().a();
        samples.push((alpha(&app), alpha(&open_transform((**live).clone(), moving)), canvas.pixels[4 * 6]));
    }
    assert!(samples.iter().all(|(open, fresh, red)| open == fresh && fresh == red), "open, reopened, canvas: {samples:?}");
}

#[test]
fn feathered_clip_preserves_coverage_when_multiple_layers_detach() {
    for case in [MaskAt::Target, MaskAt::MovingInside] {
        let (mut doc, moving, masked) = masked_clip(case);
        doc.layer_mut(masked).unwrap().vector_mask = Some(feathered_window());
        let mut extra = photocraft_doc::Layer::raster("second", doc.pixel_format());
        extra.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(17, 2, 22, 9), &[1.0; 4]);
        let id = extra.id;
        doc.layers.push(extra);
        let canvas = photocraft_compose::flatten(&doc).to_rgba8();
        let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
        app.session.add_document(doc, None);
        app.sync_views();
        app.run("layer.select", json!({"layer": moving.0})).unwrap();
        app.run("layer.select", json!({"layer": id.0, "mode":"add"})).unwrap();
        let ctx = app.ctx().clone();
        crate::transform_tool::begin(&mut app, &ctx).unwrap();
        let alpha = crate::transform_tool::moving_texel(&app, [6, 0]).0.unwrap().a();
        assert_eq!(alpha, canvas.pixels[4 * 6]);
    }
}

#[test]
fn changing_clipping_in_an_open_transform_refreshes_rectangular_masks() {
    use crate::transform_tool::{follow_edits, moving_texel, styled_composite};
    use MaskAt::*;
    let check = |app: &PhotocraftApp, canvas: &[u8]| {
        let composite = styled_composite(app, 1.0);
        for (i, rgba) in canvas.as_chunks::<4>().0.iter().enumerate() {
            let (x, y) = ((i % 32) as i32, (i / 32) as i32);
            let alpha = match &composite {
                Some(c) => (at(c, f64::from(x) + 0.5, f64::from(y) + 0.5)[3] * 255.0).round() as u8,
                None => moving_texel(app, [x, y]).0.map_or(0, |p| p.a()),
            };
            assert_eq!(alpha, rgba[0], "pixel {x},{y}");
        }
    };
    for case in [Target, Ancestor, HiddenSibling, MovingInside, Descendant] {
        let (doc, moving, toggle) = masked_clip(case);
        let mut app = open_transform(doc, moving);
        let session = app.transform_preview.as_ref().unwrap().session;
        let quad = app.ui.transform.as_ref().unwrap().session.quad();
        for cmd in [None, Some("layer.releaseClippingMask"), Some("layer.createClippingMask")] {
            if let Some(cmd) = cmd {
                app.run(cmd, json!({"layer": toggle.0})).unwrap();
                follow_edits(&mut app);
            }
            assert_eq!(active(&app), moving);
            assert_eq!(app.transform_preview.as_ref().unwrap().session, session);
            assert_eq!(app.ui.transform.as_ref().unwrap().session.quad(), quad);
            let live = &app.session.active().unwrap().doc;
            assert_eq!(live.layer(toggle).unwrap().clipped, cmd != Some("layer.releaseClippingMask"));
            let canvas = photocraft_compose::flatten(live).to_rgba8();
            check(&app, &canvas.pixels);
            check(&open_transform((**live).clone(), moving), &canvas.pixels);
        }
    }
}

#[test]
fn a_rectangular_group_recovers_from_zero_opacity_or_fill_under_the_box() {
    use crate::transform_tool::{follow_edits, moving_texel};
    use photocraft_doc::{Adjustment, Layer, LayerContent};
    let mut samples = Vec::new();
    for prop in ["opacity", "fill"] {
        for invert in [false, true] {
            let (mut doc, moving, _) = masked_clip(MaskAt::Target);
            doc.layer_mut(moving).unwrap().clipped = false;
            if invert {
                doc.layers.push(Layer::new("invert", LayerContent::Adjustment(Adjustment::Invert)));
            }
            let mut app = open_transform(doc, moving);
            for strength in [1.0, 0.0, 0.5, 1.0, 0.5] {
                app.run("layer.setProps", json!({"layer": moving.0, (prop): strength})).unwrap();
                follow_edits(&mut app);
                let opacity = app.transform_preview.as_ref().unwrap().opacity;
                assert_eq!(opacity, strength);
                let canvas = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
                for [x, y] in [[8, 8], [3, 5]] {
                    let pixel = moving_texel(&app, [x, y]).0.unwrap();
                    let alpha = f32::from(pixel.a()) * opacity;
                    let preview = if invert { 255.0 - alpha } else { alpha };
                    let red = canvas.pixels[4 * (y * 32 + x) as usize];
                    samples.push((preview.round() as u8, red));
                    if alpha > 0.0 {
                        assert_eq!(pixel.r(), if invert { 0 } else { pixel.a() });
                    }
                }
            }
        }
    }
    assert!(samples.iter().all(|(preview, canvas)| preview == canvas), "open, canvas: {samples:?}");
}

#[test]
fn changing_parent_strength_refreshes_the_moving_group_after_unclipping() {
    use crate::transform_tool::{follow_edits, moving_texel};
    let mut samples = Vec::new();
    for prop in ["opacity", "fill"] {
        let (doc, moving, parent) = masked_clip(MaskAt::MovingInside);
        let mut app = open_transform(doc, moving);
        let session = app.transform_preview.as_ref().unwrap().session;
        let quad = app.ui.transform.as_ref().unwrap().session.quad();
        for edit in [
            None,
            Some(("layer.releaseClippingMask", json!({"layer": parent.0}))),
            Some(("layer.setProps", json!({"layer": parent.0, (prop): 0.0}))),
            Some(("layer.setProps", json!({"layer": parent.0, (prop): 0.5}))),
            Some(("layer.createClippingMask", json!({"layer": parent.0}))),
            Some(("layer.setProps", json!({"layer": parent.0, (prop): 1.0}))),
        ] {
            if let Some((cmd, args)) = edit {
                app.run(cmd, args).unwrap();
                follow_edits(&mut app);
            }
            assert_eq!(active(&app), moving);
            assert_eq!(app.transform_preview.as_ref().unwrap().session, session);
            assert_eq!(app.ui.transform.as_ref().unwrap().session.quad(), quad);
            let live = &app.session.active().unwrap().doc;
            let fresh = open_transform((**live).clone(), moving);
            let canvas = photocraft_compose::flatten(live).to_rgba8();
            for [x, y] in [[8, 8], [3, 5]] {
                let alpha = |app: &PhotocraftApp| moving_texel(app, [x, y]).0.unwrap().a();
                samples.push((alpha(&app), alpha(&fresh), canvas.pixels[4 * (y * 32 + x) as usize]));
            }
        }
    }
    assert!(samples.iter().all(|(open, fresh, canvas)| open == fresh && fresh == canvas), "open, reopened, canvas: {samples:?}");
}

#[test]
fn refreshing_a_group_mask_keeps_the_transform_source() {
    let (doc, moving, _) = masked_clip(MaskAt::Target);
    let mut app = open_transform(doc, moving);
    shift(&mut app, 2.0, 1.0);
    let held = crate::transform_tool::moving_texel(&app, [8, 8]);
    app.session
        .edit("change live ink", |doc, _| {
            let area = doc.bounds();
            let ink = &mut doc.layer_mut(moving).unwrap().children_mut().unwrap()[0];
            ink.surface_mut().unwrap().fill_rect(area, &[0.0, 0.0, 0.0, 1.0]);
            Ok(())
        })
        .unwrap();
    app.run("layer.releaseClippingMask", json!({"layer": moving.0})).unwrap();
    crate::transform_tool::follow_edits(&mut app);
    assert_eq!(held.0, Some(egui::Color32::WHITE));
    assert_eq!(crate::transform_tool::moving_texel(&app, [8, 8]), held);
}

/// Moving the clipping base: the clipped layer stays where it is and shows through the base where
/// the box has taken it, as the commit leaves it.
#[test]
fn a_moving_base_keeps_showing_the_layer_clipped_to_it() {
    // The clipped layer covers the canvas: only the base decides where it shows.
    let (mut app, base, _) = app([0, 0, 200, 160]);
    begin_on(&mut app, base);
    shift(&mut app, 50.0, 0.0);
    let c = composite(&app);
    assert!(is_blue(at(&c, 130.0, 80.0)), "inside the moved base: {:?}", at(&c, 130.0, 80.0));
    assert_eq!(at(&c, 70.0, 80.0)[3], 0.0, "where the base was, nothing is drawn over the box");
    // The clipped layer is drawn with the base, not also under the box, clipped to nothing.
    assert!(!is_blue(under(&app, 130, 80)), "{:?}", under(&app, 130, 80));
    crate::transform_tool::commit(&mut app);
    assert!(app.ui.transform.is_none(), "committed");
    let doc = &app.session.active().unwrap().doc;
    let done = |x, y| photocraft_compose::render(doc, photocraft_geom::Rect::new(x, y, x + 1, y + 1)).px[0];
    assert!(is_blue(done(130, 80)) && !is_blue(done(70, 80)), "the preview showed what the commit leaves");
}

/// The clipped layer moves over the base's edge: only the part over the base shows.
#[test]
fn a_moving_clipped_layer_shows_only_through_its_base() {
    let (mut app, base, clipped) = app([20, 20, 30, 30]);
    begin_on(&mut app, clipped);
    // Now over 50..80 × 50..80: the base starts at 60.
    shift(&mut app, 30.0, 30.0);
    let c = composite(&app);
    assert!(is_blue(at(&c, 70.0, 70.0)), "over the base: {:?}", at(&c, 70.0, 70.0));
    assert_eq!(at(&c, 55.0, 70.0)[3], 0.0, "past the base's edge");
    assert_eq!(at(&c, 70.0, 55.0)[3], 0.0, "past the base's edge");
    // The base itself stays in the document under the box.
    assert!(is_red(under(&app, 90, 90)), "{:?}", under(&app, 90, 90));
    // Hiding the base while the box is open hides what is clipped to it.
    app.session
        .edit("hide", |doc, _| {
            doc.layer_mut(base).unwrap().visible = false;
            Ok(())
        })
        .unwrap();
    crate::transform_tool::follow_edits(&mut app);
    assert_eq!(at(&composite(&app), 70.0, 70.0)[3], 0.0, "the hidden base hides its clipped layer");
}

/// A layer outside any clipping group still draws its bare pixels.
#[test]
fn a_layer_in_no_clipping_group_draws_its_pixels() {
    let (mut app, _, clipped) = app([20, 20, 30, 30]);
    app.run("layer.releaseClippingMask", json!({})).unwrap();
    assert!(!app.session.active().unwrap().doc.layer(clipped).unwrap().clipped);
    begin_on(&mut app, clipped);
    assert!(crate::transform_tool::styled_composite(&app, 1.0).is_none());
}

/// Releasing the clipping mask while the box is open shows the moving layer whole, as opening the
/// box after the release does; making it again clips it again.
#[test]
fn releasing_the_clipping_mask_under_the_box_shows_the_layer_whole() {
    let (mut app, _, clipped) = app([20, 20, 30, 30]);
    begin_on(&mut app, clipped);
    shift(&mut app, 30.0, 30.0);
    assert_eq!(at(&composite(&app), 55.0, 70.0)[3], 0.0, "clipped past the base's edge");
    app.run("layer.releaseClippingMask", json!({})).unwrap();
    assert!(app.ui.transform.is_some(), "the box stays open");
    crate::transform_tool::follow_edits(&mut app);
    // Nothing clips it now: no composite, so the box draws the layer's own texels, whole and opaque.
    assert!(crate::transform_tool::styled_composite(&app, 1.0).is_none(), "the released layer is no longer composited");
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(pv.opacity > 0.99, "drawn at the layer's opacity: {}", pv.opacity);
    let (texels, _) = pv.textures.level_image(0).expect("the moving layer's texels");
    let whole = texels.pixels.iter().filter(|c| c.a() == 255 && c.b() == 255 && c.r() == 0 && c.g() == 0).count();
    assert!(whole >= 30 * 30, "the layer's texels are all there, not cut to its old base: {whole}");
    app.run("layer.createClippingMask", json!({})).unwrap();
    crate::transform_tool::follow_edits(&mut app);
    assert_eq!(at(&composite(&app), 55.0, 70.0)[3], 0.0, "clipped again");
}

/// A layer clipped while the box is open on it shows only through its base.
#[test]
fn clipping_the_layer_under_the_box_clips_its_preview() {
    let (mut app, _, clipped) = app([20, 20, 30, 30]);
    app.run("layer.releaseClippingMask", json!({})).unwrap();
    begin_on(&mut app, clipped);
    shift(&mut app, 30.0, 30.0);
    assert!(crate::transform_tool::styled_composite(&app, 1.0).is_none(), "no group yet: the bare pixels");
    app.run("layer.createClippingMask", json!({})).unwrap();
    assert!(app.ui.transform.is_some(), "the box stays open");
    crate::transform_tool::follow_edits(&mut app);
    let c = composite(&app);
    assert!(is_blue(at(&c, 70.0, 70.0)), "over the base: {:?}", at(&c, 70.0, 70.0));
    assert_eq!(at(&c, 55.0, 70.0)[3], 0.0, "past the base's edge");
}

/// A clipped adjustment layer keeps its mask while its base moves: it changes the base only where
/// the mask reveals it, as after the commit.
#[test]
fn a_masked_adjustment_clipped_to_a_moving_base_keeps_its_mask() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.run("file.new", json!({"width": 200, "height": 160, "mode": "rgb", "depth": 8})).unwrap();
    app.run("layer.new.layer", json!({ "name": "base" })).unwrap();
    app.run("select.rect", json!({"x": 60, "y": 60, "width": 40, "height": 40})).unwrap();
    app.run("edit.fill", json!({ "color": "#ff0000" })).unwrap();
    let base = active(&app);
    // The mask reveals the left of the canvas only: the base's left half.
    app.run("select.rect", json!({"x": 0, "y": 0, "width": 80, "height": 160})).unwrap();
    app.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
    app.run("layer.createClippingMask", json!({})).unwrap();
    let invert = active(&app);
    let doc = &app.session.active().unwrap().doc;
    assert!(doc.layer(invert).unwrap().clipped && doc.layer(invert).unwrap().mask.is_some(), "a masked adjustment, clipped");
    app.sync_views();
    begin_on(&mut app, base);
    let c = composite(&app);
    let cyan = |p: [f32; 4]| p[3] > 0.99 && p[0] < 0.05 && p[1] > 0.95 && p[2] > 0.95;
    assert!(cyan(at(&c, 70.0, 80.0)), "inverted where the mask reveals: {:?}", at(&c, 70.0, 80.0));
    assert!(is_red(at(&c, 90.0, 80.0)), "untouched where the mask hides: {:?}", at(&c, 90.0, 80.0));
}

/// A layer clipped to an adjustment layer shows wherever the adjustment's masks let it, as after the
/// commit: an adjustment has no pixels of its own to cut it to.
#[test]
fn a_moving_layer_clipped_to_an_adjustment_stays_visible() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.run("file.new", json!({"width": 200, "height": 160, "mode": "rgb", "depth": 8})).unwrap();
    app.run("layer.new.layer", json!({ "name": "base" })).unwrap();
    app.run("select.rect", json!({"x": 60, "y": 60, "width": 40, "height": 40})).unwrap();
    app.run("edit.fill", json!({ "color": "#ff0000" })).unwrap();
    app.run("select.deselect", json!({})).unwrap();
    app.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
    app.run("layer.new.layer", json!({ "name": "clipped" })).unwrap();
    app.run("select.rect", json!({"x": 20, "y": 20, "width": 30, "height": 30})).unwrap();
    app.run("edit.fill", json!({ "color": "#0000ff" })).unwrap();
    app.run("select.deselect", json!({})).unwrap();
    app.run("layer.createClippingMask", json!({})).unwrap();
    let clipped = active(&app);
    assert!(app.session.active().unwrap().doc.layer(clipped).unwrap().clipped, "the clipping mask is made");
    app.sync_views();
    begin_on(&mut app, clipped);
    shift(&mut app, 50.0, 50.0);
    let c = composite(&app);
    assert!(is_blue(at(&c, 85.0, 85.0)), "over the adjustment: {:?}", at(&c, 85.0, 85.0));
    crate::transform_tool::commit(&mut app);
    let doc = &app.session.active().unwrap().doc;
    let done = photocraft_compose::render(doc, photocraft_geom::Rect::new(85, 85, 86, 86)).px[0];
    assert!(is_blue(done), "the commit shows it too: {done:?}");
}

/// A flattened layer (here a fill layer) clipped while the box is open shows at its opacity once,
/// as opening the box after the clipping does.
#[test]
fn clipping_a_flattened_layer_under_the_box_keeps_its_opacity() {
    let (mut app, _, blue) = app([0, 0, 1, 1]);
    app.run("layer.delete", json!({ "layer": blue.0 })).unwrap();
    app.run("select.rect", json!({"x": 20, "y": 20, "width": 30, "height": 30})).unwrap();
    app.run("layer.newFillLayer.solidColor", json!({"color": "#0000ff"})).unwrap();
    let fill = active(&app);
    app.session
        .edit("half", |doc, _| {
            doc.layer_mut(fill).unwrap().opacity = 0.5;
            Ok(())
        })
        .unwrap();
    begin_on(&mut app, fill);
    shift(&mut app, 30.0, 30.0);
    assert!(crate::transform_tool::styled_composite(&app, 1.0).is_none(), "no group yet");
    app.run("layer.createClippingMask", json!({})).unwrap();
    crate::transform_tool::follow_edits(&mut app);
    let after = at(&composite(&app), 70.0, 70.0)[3];
    crate::transform_tool::cancel(&mut app);
    begin_on(&mut app, fill);
    shift(&mut app, 30.0, 30.0);
    let fresh = at(&composite(&app), 70.0, 70.0)[3];
    assert!(fresh > 0.0 && (after - fresh).abs() < 0.03, "clipped under the box: {after}, opened clipped: {fresh}");
}

/// A masked adjustment's Blend If judges its result, as after the commit: an Invert over a white
/// base that shows only its dark results still turns the base black where the mask reveals it.
#[test]
fn a_clipped_adjustment_with_blend_if_shows_its_result() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.run("file.new", json!({"width": 200, "height": 160, "mode": "rgb", "depth": 8})).unwrap();
    app.run("layer.new.layer", json!({ "name": "base" })).unwrap();
    app.run("select.rect", json!({"x": 60, "y": 60, "width": 40, "height": 40})).unwrap();
    app.run("edit.fill", json!({ "color": "#ffffff" })).unwrap();
    let base = active(&app);
    app.run("select.rect", json!({"x": 0, "y": 0, "width": 80, "height": 160})).unwrap();
    app.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
    app.run("layer.createClippingMask", json!({})).unwrap();
    let invert = active(&app);
    app.session
        .edit("blend if", |doc, _| {
            let dark = photocraft_doc::BlendRange { black: [0, 0], white: [127, 127] };
            doc.layer_mut(invert).unwrap().blend_if.set(0, [dark, photocraft_doc::BlendRange::FULL]);
            Ok(())
        })
        .unwrap();
    app.sync_views();
    let doc = &app.session.active().unwrap().doc;
    let committed = photocraft_compose::render(doc, photocraft_geom::Rect::new(70, 80, 71, 81)).px[0];
    assert!(committed[0] < 0.05, "the document shows the inverted base: {committed:?}");
    begin_on(&mut app, base);
    let p = at(&composite(&app), 70.0, 80.0);
    assert!(p[3] > 0.99 && p[0] < 0.05 && p[1] < 0.05 && p[2] < 0.05, "inverted under the box too: {p:?}");
}

/// A layer hidden, clipped and shown again while the box is open on it shows its pixels.
#[test]
fn a_layer_clipped_while_hidden_under_the_box_shows_when_shown() {
    let (mut app, _, blue) = app([0, 0, 1, 1]);
    app.run("layer.delete", json!({ "layer": blue.0 })).unwrap();
    app.run("select.rect", json!({"x": 20, "y": 20, "width": 30, "height": 30})).unwrap();
    app.run("layer.newFillLayer.solidColor", json!({"color": "#0000ff"})).unwrap();
    let fill = active(&app);
    begin_on(&mut app, fill);
    shift(&mut app, 30.0, 30.0);
    let visible = |app: &mut PhotocraftApp, on: bool| {
        app.session
            .edit("visibility", |doc, _| {
                doc.layer_mut(fill).unwrap().visible = on;
                Ok(())
            })
            .unwrap();
        crate::transform_tool::follow_edits(app);
    };
    visible(&mut app, false);
    app.run("layer.createClippingMask", json!({})).unwrap();
    crate::transform_tool::follow_edits(&mut app);
    visible(&mut app, true);
    assert!(is_blue(at(&composite(&app), 70.0, 70.0)), "{:?}", at(&composite(&app), 70.0, 70.0));
}

/// A mask turned off on a layer clipped to the moving base while the box is open shows that layer
/// where the mask hid it, as after the commit.
#[test]
fn a_mask_changed_on_a_still_clipped_layer_shows_under_the_box() {
    let (mut app, base, clipped) = app([0, 0, 200, 160]);
    app.session
        .edit("hide all", |doc, _| {
            doc.layer_mut(clipped).unwrap().mask = Some(photocraft_doc::LayerMask::hide_all());
            Ok(())
        })
        .unwrap();
    app.sync_views();
    begin_on(&mut app, base);
    assert!(is_red(at(&composite(&app), 80.0, 80.0)), "the mask hides the clipped layer: {:?}", at(&composite(&app), 80.0, 80.0));
    app.session
        .edit("mask off", |doc, _| {
            doc.layer_mut(clipped).unwrap().mask.as_mut().unwrap().enabled = false;
            Ok(())
        })
        .unwrap();
    crate::transform_tool::follow_edits(&mut app);
    assert!(is_blue(at(&composite(&app), 80.0, 80.0)), "the mask is off: {:?}", at(&composite(&app), 80.0, 80.0));
}

/// A base with no fill hides what is clipped to it, under the box as after the commit.
#[test]
fn a_base_with_no_fill_hides_the_moving_clipped_layer() {
    let (mut app, base, clipped) = app([20, 20, 30, 30]);
    app.session
        .edit("no fill", |doc, _| {
            doc.layer_mut(base).unwrap().fill_opacity = 0.0;
            Ok(())
        })
        .unwrap();
    app.sync_views();
    begin_on(&mut app, clipped);
    shift(&mut app, 30.0, 30.0);
    let shown = at(&composite(&app), 70.0, 70.0);
    crate::transform_tool::commit(&mut app);
    let doc = &app.session.active().unwrap().doc;
    let done = photocraft_compose::render(doc, photocraft_geom::Rect::new(70, 70, 71, 71)).px[0];
    assert!(!is_blue(done), "the commit hides it: {done:?}");
    assert_eq!(shown[3], 0.0, "the box hides it too: {shown:?}");
}

/// A layer in a group, clipped while the group is hidden and the box is open on it, shows its
/// pixels when the group is shown again.
#[test]
fn a_layer_clipped_while_its_group_is_hidden_shows_when_shown() {
    let (mut app, base, blue) = app([0, 0, 1, 1]);
    app.run("layer.delete", json!({ "layer": blue.0 })).unwrap();
    app.run("layer.select", json!({ "layer": base.0 })).unwrap();
    app.run("layer.groupLayers", json!({})).unwrap();
    app.run("layer.select", json!({ "layer": base.0 })).unwrap();
    app.run("select.rect", json!({"x": 20, "y": 20, "width": 30, "height": 30})).unwrap();
    app.run("layer.newFillLayer.solidColor", json!({"color": "#0000ff"})).unwrap();
    let fill = active(&app);
    let doc = &app.session.active().unwrap().doc;
    let group = doc.path_of(fill).filter(|p| p.len() == 2).and_then(|p| doc.layer_at(&p[..1])).map(|g| g.id).expect("the fill layer is in the group");
    begin_on(&mut app, fill);
    shift(&mut app, 30.0, 30.0);
    let visible = |app: &mut PhotocraftApp, on: bool| {
        app.session
            .edit("visibility", |doc, _| {
                doc.layer_mut(group).unwrap().visible = on;
                Ok(())
            })
            .unwrap();
        crate::transform_tool::follow_edits(app);
    };
    visible(&mut app, false);
    app.run("layer.createClippingMask", json!({})).unwrap();
    crate::transform_tool::follow_edits(&mut app);
    visible(&mut app, true);
    assert!(is_blue(at(&composite(&app), 70.0, 70.0)), "{:?}", at(&composite(&app), 70.0, 70.0));
}

/// A layer with Blend If clipped to the moving base shows as much of it under the box as after
/// the commit: its Blend If is applied once.
#[test]
fn blend_if_on_a_layer_clipped_to_a_moving_base_applies_once() {
    let (mut app, base, clipped) = app([0, 0, 200, 160]);
    app.session
        .edit("blend if", |doc, _| {
            let part = photocraft_doc::BlendRange { black: [0, 0], white: [0, 55] };
            doc.layer_mut(clipped).unwrap().blend_if.set(0, [part, photocraft_doc::BlendRange::FULL]);
            Ok(())
        })
        .unwrap();
    app.sync_views();
    let doc = &app.session.active().unwrap().doc;
    let committed = photocraft_compose::render(doc, photocraft_geom::Rect::new(80, 80, 81, 81)).px[0];
    assert!(committed[2] > 0.2 && committed[0] > 0.2, "the document shows blue partly over red: {committed:?}");
    begin_on(&mut app, base);
    let p = at(&composite(&app), 80.0, 80.0);
    assert!((p[2] - committed[2]).abs() < 0.05 && (p[0] - committed[0]).abs() < 0.05, "as much blue under the box: {p:?}, committed: {committed:?}");
}

/// A layer clipped to a still base in a group shows when the group's opacity is raised while the
/// box is open on it, as when the box is opened after.
#[test]
fn a_group_made_opaque_under_the_box_shows_the_moving_clipped_layer() {
    let (mut app, base, clipped) = app([20, 20, 30, 30]);
    app.run("layer.select", json!({ "layer": base.0 })).unwrap();
    app.run("layer.groupLayers", json!({})).unwrap();
    let doc = &app.session.active().unwrap().doc;
    let group = doc.path_of(base).filter(|p| p.len() == 2).and_then(|p| doc.layer_at(&p[..1])).map(|g| g.id).expect("the base is in a group");
    // The blue layer joins the group above the base, clipped to it.
    app.run("layer.select", json!({ "layer": clipped.0 })).unwrap();
    app.run("layer.delete", json!({ "layer": clipped.0 })).unwrap();
    app.run("layer.select", json!({ "layer": base.0 })).unwrap();
    app.run("select.rect", json!({"x": 20, "y": 20, "width": 30, "height": 30})).unwrap();
    app.run("layer.new.layer", json!({ "name": "blue" })).unwrap();
    app.run("edit.fill", json!({ "color": "#0000ff" })).unwrap();
    app.run("select.deselect", json!({})).unwrap();
    app.run("layer.createClippingMask", json!({})).unwrap();
    let blue = active(&app);
    let opacity = |app: &mut PhotocraftApp, o: f32| {
        app.session
            .edit("opacity", |doc, _| {
                doc.layer_mut(group).unwrap().opacity = o;
                Ok(())
            })
            .unwrap();
        crate::transform_tool::follow_edits(app);
    };
    opacity(&mut app, 0.0);
    begin_on(&mut app, blue);
    shift(&mut app, 30.0, 30.0);
    opacity(&mut app, 1.0);
    assert!(is_blue(at(&composite(&app), 70.0, 70.0)), "{:?}", at(&composite(&app), 70.0, 70.0));
}

/// A moving base that is not a pixel layer (a fill layer with a mask) carries the layer clipped to
/// it to where the box takes it, with its mask applied once.
#[test]
fn a_moving_fill_layer_base_carries_its_clipped_layer() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.run("file.new", json!({"width": 200, "height": 160, "mode": "rgb", "depth": 8})).unwrap();
    app.run("select.rect", json!({"x": 60, "y": 60, "width": 40, "height": 40})).unwrap();
    app.run("layer.newFillLayer.solidColor", json!({"color": "#ff0000"})).unwrap();
    let base = active(&app);
    app.run("layer.new.layer", json!({ "name": "clipped" })).unwrap();
    app.run("select.all", json!({})).unwrap();
    app.run("edit.fill", json!({ "color": "#0000ff" })).unwrap();
    app.run("select.deselect", json!({})).unwrap();
    app.run("layer.createClippingMask", json!({})).unwrap();
    app.sync_views();
    begin_on(&mut app, base);
    shift(&mut app, 50.0, 0.0);
    let c = composite(&app);
    assert!(is_blue(at(&c, 130.0, 80.0)), "inside the moved base: {:?}", at(&c, 130.0, 80.0));
    assert_eq!(at(&c, 70.0, 80.0)[3], 0.0, "where the base was, nothing is drawn over the box");
    crate::transform_tool::commit(&mut app);
    let doc = &app.session.active().unwrap().doc;
    let done = |x, y| photocraft_compose::render(doc, photocraft_geom::Rect::new(x, y, x + 1, y + 1)).px[0];
    assert!(is_blue(done(130, 80)) && !is_blue(done(70, 80)), "the preview showed what the commit leaves");
}
