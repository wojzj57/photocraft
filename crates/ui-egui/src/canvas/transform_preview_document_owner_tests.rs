//! A split view's `primary` flag names the tool host's document, not the
//! open Free Transform's. The canvas over the other document must not drive
//! the box or hand its picture to that canvas's pass.

use egui::{Rect, pos2, vec2};
use serde_json::json;

use crate::PhotocraftApp;
use crate::canvas::{canvas_view, document_display::CanvasHost};

/// Two documents whose canvases run in one frame side by side. Only `idx == 1`
/// is the primary canvas; the box is open on document 0.
#[test]
fn a_secondary_canvas_does_not_drive_the_other_documents_transform() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.run("file.new", json!({"width": 40, "height": 30, "name": "boxed"})).unwrap();
    app.run("file.new", json!({"width": 40, "height": 30, "name": "other"})).unwrap();
    app.sync_views();
    app.session.set_active(0);
    let ctx = app.ctx().clone();
    crate::transform_tool::begin(&mut app, &ctx).unwrap();
    let home = crate::transform_tool::preview_doc_id(&app).expect("the box has a preview");
    assert_eq!(home, app.session.documents()[0].doc.id);
    assert_ne!(home, app.session.documents()[1].doc.id);
    let box_session = app.ui.transform.as_ref().unwrap().id;
    app.session.set_active(1);

    let left = Rect::from_min_size(pos2(20., 20.), vec2(80., 70.));
    let right = left.translate(vec2(120., 0.));
    let mut shown = [false, false];
    let mut pass = ctx.run_ui(
        egui::RawInput { screen_rect: Some(Rect::from_min_size(egui::Pos2::ZERO, vec2(260., 120.))), ..Default::default() },
        |ui| {
            egui::CentralPanel::default().frame(egui::Frame::NONE).show(ui, |ui| {
                for (idx, rect) in [(1, right), (0, left)] {
                    let view = app.ui.views[idx].clone();
                    let (_, _) = canvas_view(&mut app, ui, CanvasHost::main(idx), rect, view, idx == 1);
                    // The box has no controls on the other document's canvas: its
                    // session stays untouched and its preview keeps the home doc.
                    shown[idx] = app.ui.transform.as_ref().is_some_and(|t| t.id == box_session);
                }
            });
        },
    );
    pass.textures_delta.clear();
    assert!(shown[0] && shown[1], "the boxed document's session stays open on both canvases");
    assert_eq!(crate::transform_tool::preview_doc_id(&app), Some(home));
}
