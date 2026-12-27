use super::{app_with_square, begin, move_box, open, quad_of};
use crate::PhotocraftApp;
use photocraft_doc::{LayerContent, LayerId, SmartObject};
use photocraft_geom::Rect;
use serde_json::json;

fn convert_and_blur(app: &mut PhotocraftApp) -> LayerId {
    app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.session.execute("filter.blur.gaussianBlur", json!({"radius": 2.0})).unwrap();
    app.session.active().unwrap().active_layer.unwrap()
}

fn smart(app: &PhotocraftApp, id: LayerId) -> &SmartObject {
    let LayerContent::Smart(smart) = &app.session.active().unwrap().doc.layer(id).unwrap().content else { panic!("expected a Smart Object") };
    smart
}

fn cached_alpha(app: &PhotocraftApp, id: LayerId, [x, y]: [i32; 2]) -> f32 {
    smart(app, id).cache.as_ref().unwrap().rgba(x, y)[3]
}

fn preview_color(app: &PhotocraftApp, [x, y]: [i32; 2]) -> egui::Color32 {
    let t = open(app);
    let preview = app.transform_preview.as_ref().unwrap();
    let (left, top) = match (t.placed, preview.several.as_ref()) {
        (Some(p), _) => (p.frame.x0 as i32, p.frame.y0 as i32),
        (_, Some(s)) => (s.rect.x0, s.rect.y0),
        _ => {
            let frame = t.session.rect();
            (frame.x0 as i32, frame.y0 as i32)
        }
    };
    let (image, _) = preview.textures.level_image(0).unwrap();
    let (x, y) = (x - left, y - top);
    if x < 0 || y < 0 || x as usize >= image.size[0] || y as usize >= image.size[1] {
        return egui::Color32::TRANSPARENT;
    }
    image.pixels[y as usize * image.size[0] + x as usize]
}

#[test]
fn a_filtered_source_keeps_its_pixels_and_frame_when_a_parent_is_unclipped() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    let mut samples = Vec::new();
    for offset in [false, true] {
        let mut app = app_with_square(80, Rect::new(16, 16, 40, 40));
        app.background_jobs = false;
        let id = if offset {
            app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
            app.session.execute("filter.other.offset", json!({"horizontal": 32, "undefinedAreas": "transparent"})).unwrap();
            app.session.active().unwrap().active_layer.unwrap()
        } else {
            convert_and_blur(&mut app)
        };
        let cache = cached_alpha(&app, id, [16, 26]);
        assert!(cache < 0.95);
        app.session
            .edit("clip the parent", |doc, _| {
                let mut black = Layer::raster("base", doc.pixel_format());
                black.surface_mut().unwrap().fill_rect(doc.bounds(), &[0.0, 0.0, 0.0, 1.0]);
                let mut group = Layer::group("window", vec![doc.layer(id).unwrap().clone()]);
                group.clipped = true;
                group.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(8.5, 8.5), (44.5, 8.5), (44.5, 48.5), (8.5, 48.5)])])));
                doc.layers.clear();
                doc.layers.extend([black, group]);
                Ok(())
            })
            .unwrap();
        let parent = app.session.active().unwrap().doc.layers[1].id;
        let ctx = app.ctx().clone();
        begin(&mut app, &ctx).unwrap();
        move_box(&mut app, 7.0, 3.0);
        let quad = quad_of(open(&app));
        let texture = |app: &PhotocraftApp| super::super::draw::texture_quad(open(app), app.transform_preview.as_ref().unwrap());
        let bounds = texture(&app);
        for command in [None, Some("layer.releaseClippingMask"), Some("layer.createClippingMask")] {
            if let Some(cmd) = command {
                app.run(cmd, json!({"layer": parent.0})).unwrap();
                super::super::follow_edits(&mut app);
            }
            let live = &app.session.active().unwrap().doc;
            assert_eq!(live.layer(parent).unwrap().clipped, command != Some("layer.releaseClippingMask"));
            assert_eq!(cached_alpha(&app, id, [16, 26]), cache);
            assert_eq!(quad_of(open(&app)), quad);
            assert_eq!(texture(&app), bounds);
            assert_eq!(app.transform_preview.as_ref().unwrap().textures.size(), [24, 24]);
            let mut fresh = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
            fresh.session.add_document((**live).clone(), None);
            fresh.sync_views();
            fresh.run("layer.select", json!({"layer": id.0})).unwrap();
            let ctx = fresh.ctx().clone();
            begin(&mut fresh, &ctx).unwrap();
            let mut differences = 0;
            for x in 0..80 {
                for y in 0..80 {
                    let expected = if (16..40).contains(&x) && (16..40).contains(&y) { egui::Color32::RED } else { egui::Color32::TRANSPARENT };
                    assert_eq!(preview_color(&fresh, [x, y]), expected);
                    differences += usize::from(preview_color(&app, [x, y]) != expected);
                }
            }
            samples.push((preview_color(&app, [16, 26]).a(), preview_color(&fresh, [16, 26]).a(), differences));
        }
    }
    assert!(samples.iter().all(|&(live, fresh, n)| live == fresh && n == 0), "open, reopened, different pixels: {samples:?}");
}
