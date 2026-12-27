//! Free Transform keeps a clipping group clipped while the box is open (#6700), through the real
//! session: the clipping mask made by its command, the box opened on either layer and moved, and
//! the composite the canvas draws for the moving layer.

use egui::ColorImage;
use photocraft_doc::LayerId;
use serde_json::json;

use crate::PhotocraftApp;
use craft::imaging::ui::transform_preview::StylePlan;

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
