//! Direct-draw evidence for the split-view Free Transform owner check: the
//! canvas belonging to the open preview's document gets the preview's picture,
//! and the other document's canvas gets none. Pure in-memory egui passes, no
//! device, window or adapter.
use crate::PhotocraftApp;
use crate::canvas::{canvas_view, document_display::CanvasHost};
use egui::{Rect, TextureId, pos2, vec2};
use serde_json::json;
/// Two same-sized documents with a painted square in each. The box is opened
/// on document 0; document 1 is made active and is the primary canvas, so
/// `primary` alone would let the wrong canvas drive the box.
fn split() -> Box<PhotocraftApp> {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    for (name, color) in [("boxed", "#ff0000"), ("other", "#0000ff")] {
        app.run("file.new", json!({"width": 40, "height": 30, "name": name})).unwrap();
        app.run("layer.new.layer", json!({"name": "Ink"})).unwrap();
        app.run("select.rect", json!({"x": 8, "y": 6, "width": 24, "height": 18})).unwrap();
        app.run("edit.fill", json!({"color": color})).unwrap();
        app.run("select.deselect", json!({})).unwrap();
    }
    app.sync_views();
    app.session.set_active(0);
    let ctx = app.ctx().clone();
    crate::transform_tool::begin(&mut app, &ctx).unwrap();
    assert!(app.transform_preview.as_ref().unwrap().ready(), "the box's CPU preview is ready");
    app.session.set_active(1);
    app
}
/// The distinct texture ids drawn by a canvas pass, in the document's picture
/// area (the canvas body's own rect), ignoring the pasteboard and chrome.
fn picture_textures(pass: &egui::FullOutput, body: Rect) -> Vec<TextureId> {
    fn walk(sh: &egui::Shape, body: Rect, found: &mut Vec<TextureId>) {
        match sh {
            egui::Shape::Vec(v) => v.iter().for_each(|s| walk(s, body, found)),
            egui::Shape::PaintChunk(v) => v.iter().for_each(|c| walk(&c.shape, body, found)),
            egui::Shape::Mesh(m) if !m.is_empty() => {
                let r = egui::Rect::from_points(&m.vertices.iter().map(|v| v.pos).collect::<Vec<_>>());
                if body.contains_rect(r) && m.texture_id != TextureId::default() && !found.contains(&m.texture_id) {
                    found.push(m.texture_id);
                }
            }
            _ => {}
        }
    }
    let mut found = Vec::new();
    for clipped in &pass.shapes {
        walk(&clipped.shape, body, &mut found);
    }
    found
}
/// One frame with both canvases side by side. Returns the picture textures of
/// each canvas and whether the box's session survived the pass.
fn frame(app: &mut PhotocraftApp, left: Rect, right: Rect) -> (Vec<TextureId>, Vec<TextureId>) {
    let ctx = app.ctx().clone();
    let mut pass = ctx.run_ui(egui::RawInput { screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, vec2(260., 120.))), ..Default::default() }, |ui| {
        egui::CentralPanel::default().frame(egui::Frame::NONE).show(ui, |ui| {
            for (idx, rect) in [(1usize, right), (0usize, left)] {
                let view = app.ui.views[idx].clone();
                let _ = canvas_view(app, ui, CanvasHost::main(idx), rect, view, idx == 1);
            }
        });
    });
    pass.textures_delta.clear();
    (picture_textures(&pass, left), picture_textures(&pass, right))
}
#[test]
fn only_the_preview_documents_canvas_draws_the_transform_picture() {
    let mut app = split();
    let left = Rect::from_min_size(pos2(20., 20.), vec2(80., 70.));
    let right = left.translate(vec2(120., 0.));
    let home = crate::transform_tool::preview_doc_id(&app).unwrap();
    assert_eq!(home, app.session.documents()[0].doc.id);
    assert_ne!(home, app.session.documents()[1].doc.id);
    assert_eq!(app.session.active().unwrap().doc.id, app.session.documents()[1].doc.id, "the other document is active");
    let (boxed, other) = frame(&mut app, left, right);
    assert_eq!(boxed.len(), 2, "the box's canvas draws the document and its transform preview: {boxed:?}");
    assert_eq!(other.len(), 2, "the other canvas draws only its own document and checker: {other:?}");
    let extra: Vec<_> = boxed.iter().filter(|id| !other.contains(id)).collect();
    assert_eq!(extra.len(), 1, "the transform preview texture is drawn only on the box's canvas: {boxed:?} vs {other:?}");
    let preview_texture = *extra[0];
    assert_eq!(other.iter().filter(|id| **id == preview_texture).count(), 0, "the other document's canvas has no such picture");
    assert_eq!(crate::transform_tool::preview_doc_id(&app), Some(home), "the preview still belongs to its own document");
}
/// The other document's canvas must not consume the transform's input: an
/// Escape in the frame with both canvases leaves the box open when it is not
/// the host of the preview's document.
#[test]
fn a_foreign_canvas_does_not_consume_the_transform_input() {
    let mut app = split();
    let home = crate::transform_tool::preview_doc_id(&app).unwrap();
    let left = Rect::from_min_size(pos2(20., 20.), vec2(80., 70.));
    let right = left.translate(vec2(120., 0.));
    let ctx = app.ctx().clone();
    let escape = egui::Event::Key { key: egui::Key::Escape, physical_key: None, pressed: true, repeat: false, modifiers: Default::default() };
    let mut pass = ctx.run_ui(
        egui::RawInput { screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, vec2(260., 120.))), events: vec![escape], ..Default::default() },
        |ui| {
            egui::CentralPanel::default().frame(egui::Frame::NONE).show(ui, |ui| {
                for (idx, rect) in [(1usize, right), (0usize, left)] {
                    let view = app.ui.views[idx].clone();
                    let _ = canvas_view(&mut app, ui, CanvasHost::main(idx), rect, view, idx == 1);
                }
            });
        },
    );
    pass.textures_delta.clear();
    assert!(app.ui.transform.is_some(), "the box survives a frame on the foreign primary canvas");
    assert_eq!(crate::transform_tool::preview_doc_id(&app), Some(home));
}

/// Recovery negative control: after cancel, no canvas has a preview
/// belonging to the box's document, and the CPU preview state is released.
#[test]
fn ending_the_box_leaves_no_preview_on_either_canvas() {
    let mut app = split();
    let left = Rect::from_min_size(pos2(20., 20.), vec2(80., 70.));
    let right = left.translate(vec2(120., 0.));
    let before = frame(&mut app, left, right);
    assert_eq!(before.0.iter().filter(|id| !before.1.contains(id)).count(), 1, "cancel: the preview is drawn before the box ends");
    crate::transform_tool::cancel(&mut app);
    assert!(app.transform_preview.is_none(), "cancel: the CPU preview state is released");
    assert!(app.ui.transform.is_none(), "cancel: the box is gone");
    assert_eq!(crate::transform_tool::preview_doc_id(&app), None, "cancel: no canvas owns a preview");
    let after = frame(&mut app, left, right);
    assert_eq!(crate::transform_tool::preview_doc_id(&app), None, "cancel: the frame still owns no preview: {after:?}");
}
