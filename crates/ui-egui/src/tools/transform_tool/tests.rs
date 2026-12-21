use super::*;
use craft::behavior::geometry::quad::BoxState;
use craft::behavior::kurbo::{Point, Rect, Vec2};
use craft::behavior::{EditEvent, EditEvents, GestureId, Mixed};
use craft::draw::ui::transform::{TransformChoice, TransformEdit, TransformMenuWords};
use craft::i18n::WordSet;
use craft::imaging::trace::{MaskSource, outline};
use craft::imaging::ui::warp::{CylinderValues, WarpMesh, WarpSplit};
use photocraft_engine::color_cmds::ColorExt;

use super::preview::AbovePlan;
use super::warp::{cylinder_edit, cylinder_values, grid_edit};
use crate::state::{FreeTransform, SessionWarp};

// ---- Helpers ----

type Harness = egui_kittest::Harness<'static, Box<PhotocraftApp>>;

/// An app inside a window, run frame by frame as the desktop app is.
fn harness(app: Box<PhotocraftApp>, size: egui::Vec2) -> Harness {
    // The harness runs on the app's own context, so what the app set up on it (the runtime, the command catalog) is there.
    egui_kittest::Harness::builder().with_context(app.ctx().clone()).with_size(size).with_max_steps(64).with_step_dt(1.0 / 60.0).build_eframe(move |cc| {
        PhotocraftApp::setup_context(&cc.egui_ctx, Default::default());
        app
    })
}

/// The corners of `[x0, y0, x1, y1]`, clockwise from the top left.
fn corners(r: [f64; 4]) -> [[f64; 2]; 4] {
    [[r[0], r[1]], [r[2], r[1]], [r[2], r[3]], [r[0], r[3]]]
}

/// The open Free Transform.
fn open(app: &PhotocraftApp) -> &FreeTransform {
    app.ui.transform.as_ref().expect("a Free Transform is open")
}

/// The box's corners as arrays.
fn quad_of(t: &FreeTransform) -> [[f64; 2]; 4] {
    t.session.quad().map(|p| [p.x, p.y])
}

/// The box's frame as `[x0, y0, x1, y1]`.
fn rect_of(t: &FreeTransform) -> [f64; 4] {
    let r = t.session.rect();
    [r.x0, r.y0, r.x1, r.y1]
}

/// Puts the box on `quad`, keeping its reference point, as one `Set` edit of the session.
fn set_quad(app: &mut PhotocraftApp, quad: [[f64; 2]; 4]) {
    app.ui.transform.as_mut().unwrap().edit_box(|b| *b = BoxState::new(quad.map(|[x, y]| Point::new(x, y)), b.pivot));
}

/// Moves the box and its reference point by (`dx`, `dy`).
fn move_box(app: &mut PhotocraftApp, dx: f64, dy: f64) {
    app.ui.transform.as_mut().unwrap().edit_box(|b| *b = b.moved(Vec2::new(dx, dy)));
}

/// Scales the box along its own axes about its reference point.
fn scale_box(app: &mut PhotocraftApp, kx: f64, ky: f64) {
    app.ui.transform.as_mut().unwrap().edit_box(|b| *b = b.scaled_about_pivot(kx, ky));
}

/// Turns the box by `radians` about its reference point.
fn turn_box(app: &mut PhotocraftApp, radians: f64) {
    app.ui.transform.as_mut().unwrap().edit_box(|b| *b = b.turned_about_pivot(radians));
}

/// Puts `warp` on the session, as Warp mode holds it (on type when the layer is type).
fn set_warp(app: &mut PhotocraftApp, warp: Warp) {
    let (on_type, now) = (warps_type(app), app.nudge_bundle.now);
    let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Warp(SessionWarp::new(warp, on_type)), now);
}

/// The warp of the open Warp mode.
fn session_warp(app: &PhotocraftApp) -> &SessionWarp {
    open(app).session.warp().expect("Warp mode")
}

/// The Warp mode's mesh.
fn warp_mesh(app: &PhotocraftApp) -> WarpMesh {
    session_warp(app).mesh.clone()
}

/// Ends a run of edits as its own undo step of the session.
fn settle(app: &mut PhotocraftApp) {
    let now = app.nudge_bundle.now;
    app.ui.transform.as_mut().unwrap().session.settle(now, false);
}

/// One box gesture, `Begin`, an `Update` per state and `Commit` of the last, applied the way the box
/// reports a drag (`id` names the gesture).
fn box_events(app: &mut PhotocraftApp, id: u64, states: &[BoxState]) {
    let now = 0.0;
    let session = &mut app.ui.transform.as_mut().unwrap().session;
    let (gesture, before) = (GestureId::new(id), *session.state());
    let mut events = vec![EditEvent::begin(gesture, Mixed::Same(before), "Transform".into(), None)];
    events.extend(states.iter().map(|s| EditEvent::update(gesture, *s)));
    events.push(EditEvent::commit(gesture, Mixed::Same(before), *states.last().expect("a state to end on")));
    for event in events {
        let _ = session.apply(TransformEdit::Box(event), now);
    }
}

/// One warp-grid gesture that ends on `to`, handed to the warp driver.
fn pull_mesh(app: &mut PhotocraftApp, id: u64, to: WarpMesh) {
    let (gesture, before) = (GestureId::new(id), warp_mesh(app));
    let mut events = EditEvents::new();
    events.push(EditEvent::begin(gesture, Mixed::Same(before.clone()), "Warp".into(), None));
    events.push(EditEvent::update(gesture, to.clone()));
    events.push(EditEvent::commit(gesture, Mixed::Same(before), to));
    grid_edit(app, &events, false);
}

/// The cylinder's values as the warp holds them.
fn cylinder_of(app: &PhotocraftApp) -> [f64; 7] {
    cylinder_values(&session_warp(app).warp).expect("a cylinder warp").to_array()
}

/// One cylinder gesture that ends on `to`, handed to the cylinder driver.
fn drag_cylinder(app: &mut PhotocraftApp, id: u64, to: [f64; 7]) {
    let (gesture, before, after) = (GestureId::new(id), CylinderValues::from_array(cylinder_of(app)), CylinderValues::from_array(to));
    let mut events = EditEvents::new();
    events.push(EditEvent::begin(gesture, Mixed::Same(before), "Cylinder".into(), None));
    events.push(EditEvent::update(gesture, after));
    events.push(EditEvent::commit(gesture, Mixed::Same(before), after));
    cylinder_edit(app, &events);
}

// ---- Dropped files and placing ----

#[test]
fn editing_the_contents_of_a_dropped_file_keeps_the_layer() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));

    app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.sync_views();

    app.session.execute("layer.duplicate", json!({"inPlace": true})).unwrap();
    app.sync_views();

    let parent_id = app.session.active().unwrap().doc.id;
    let placed_layer = app.session.active().unwrap().active_layer.unwrap();

    let app_ctx = app.ctx().clone();
    begin_placed(&mut app, &app_ctx).unwrap();

    app.session.execute("layer.smartObjects.editContents", json!({})).unwrap();

    assert_ne!(app.session.active().unwrap().doc.id, parent_id, "Edit Contents should activate the child document");

    end_if_left(&mut app);

    let parent = app.session.documents().iter().find(|st| st.doc.id == parent_id);

    assert!(parent.is_some_and(|st| st.doc.layer(placed_layer).is_some()), "the placed Smart Object must remain in the parent document");
    assert!(app.ui.transform.is_none(), "the transform session should end");
    assert!(app.transform_preview.is_none(), "the transform preview should end");
}

/// #8492: Preferences ▸ General ▸ Skip Transform when Placing (off by default) places a file
/// without opening Free Transform on it, as in the reference app.
#[test]
fn skip_transform_when_placing_leaves_the_place_without_a_box() {
    for skip in [false, true] {
        let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
        app.session.execute("prefs.set", json!({"path": "general.skipTransformWhenPlacing", "value": skip})).unwrap();
        app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
        app.session.execute("layer.duplicate", json!({"inPlace": true})).unwrap();
        app.sync_views();
        let placed = app.session.active().unwrap().active_layer.unwrap();
        let app_ctx = app.ctx().clone();
        begin_placed(&mut app, &app_ctx).unwrap();
        assert_eq!(app.ui.transform.is_some(), !skip, "skip {skip}: Free Transform opens only with the preference off");
        assert!(app.session.active().unwrap().doc.layer(placed).is_some(), "skip {skip}: the placed layer stays");
    }
}

/// Polls the app's background jobs until they have all landed.
fn land_jobs(app: &mut PhotocraftApp) {
    let ctx = app.ctx().clone();
    for _ in 0..2000 {
        crate::jobs_ui::tick(app, &ctx);
        if !app.session.has_jobs() {
            return;
        }
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
    panic!("the background jobs never landed");
}

/// A smart object placed the way a dropped file is (the last step made it), in Free Transform
/// and moved 8 px right, with commits running in the background as in the desktop app:
/// (app, the placed layer, its frame before the move, history steps before the place).
fn moved_place() -> (Box<PhotocraftApp>, LayerId, photocraft_geom::Rect, usize) {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    let steps = app.session.active().unwrap().history.past_len();
    app.session.execute("layer.duplicate", json!({"inPlace": true})).unwrap();
    app.sync_views();
    let st = app.session.active().unwrap();
    let placed = st.active_layer.unwrap();
    let frame = photocraft_engine::transform_cmds::transform_frame(&st.doc, st.doc.layer(placed).unwrap());
    let app_ctx = app.ctx().clone();
    begin_placed(&mut app, &app_ctx).unwrap();
    move_box(&mut app, 8.0, 0.0);
    app.background_jobs = true;
    (app, placed, frame, steps)
}

/// Supply a failing build through the same deferred preview path as a Move handle drag.
fn defer_failing_preview(app: &mut PhotocraftApp, ctx: &egui::Context) {
    let transform = app.ui.transform.take().unwrap();
    let doc = app.session.active().unwrap().doc.clone();
    let cooperative = app.session.cooperative_jobs();
    app.session.set_cooperative_jobs(true);
    preview::open_preview(app, ctx, begin::Entry::Controls, transform, doc, |_| Err("preview failed".into())).unwrap();
    app.session.set_cooperative_jobs(cooperative);
}

#[test]
fn a_failed_transform_preview_keeps_the_live_canvas_during_apply() {
    let (mut app, layer, before, _) = moved_place();
    let ctx = app.ctx().clone();
    defer_failing_preview(&mut app, &ctx);
    app.session
        .edit("opacity", |doc, _| {
            doc.layer_mut(layer).unwrap().opacity = 0.5;
            Ok(())
        })
        .unwrap();

    commit(&mut app);
    let job = committing(&app).expect("the transform is applying in the background");
    preview::finish_preview(&mut app, &ctx, true);
    assert_eq!(committing(&app), Some(job), "preview failure leaves the Apply job running");
    let idx = app.session.active_index().unwrap();
    let live = app.session.active().unwrap().doc.clone();
    let (shown, _) = crate::canvas::display_doc(&mut app, idx);
    assert!(Arc::ptr_eq(&shown, &live), "the canvas keeps the current document");

    land_jobs(&mut app);
    assert_eq!(frame_of(&app, layer), Some(before.translate(8, 0)), "Apply still moves the layer");
}

#[test]
fn a_refused_apply_closes_a_failed_preview() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    let live = app.session.active().unwrap().doc.clone();
    let history = app.session.active().unwrap().history.past_len();
    begin(&mut app, &ctx).unwrap();
    scale_box(&mut app, 100_000.0, 100_000.0);
    defer_failing_preview(&mut app, &ctx);
    app.background_jobs = true;

    commit(&mut app);
    let job = committing(&app).expect("Apply starts a worker");
    preview::finish_preview(&mut app, &ctx, true);
    assert_eq!(committing(&app), Some(job), "the preview failure does not cancel Apply");
    land_jobs(&mut app);

    assert!(app.ui.transform.is_none() && app.transform_preview.is_none(), "the refused Apply leaves no failed box to edit");
    assert!(app.ui.status.contains("too large to transform"), "{}", app.ui.status);
    let state = app.session.active().unwrap();
    assert!(Arc::ptr_eq(&state.doc, &live));
    assert_eq!(state.history.past_len(), history);
    begin(&mut app, &ctx).unwrap();
    assert!(preview_ready(&app), "a new transform can display the live layer");
}

fn frame_of(app: &PhotocraftApp, layer: LayerId) -> Option<photocraft_geom::Rect> {
    let st = app.session.active()?;
    Some(photocraft_engine::transform_cmds::transform_frame(&st.doc, st.doc.layer(layer)?))
}

/// #5665: picking another tool or selecting another layer while a dropped file is in Free
/// Transform applies the transform when the commit runs in the background too. Ending the
/// box used to cancel that commit, which took the dropped file back (or left a transformed
/// layer where it was).
#[test]
fn another_tool_or_layer_applies_a_transform_committed_in_the_background() {
    for by_layer in [false, true] {
        let (mut app, placed, frame, steps) = moved_place();
        if by_layer {
            let below = app.session.active().unwrap().doc.layers.iter().map(|l| l.id).find(|id| *id != placed).unwrap();
            app.run("layer.select", json!({"layer": below.0})).unwrap();
        } else {
            app.ui.tool = if app.ui.tool == Tool::Brush { Tool::Move } else { Tool::Brush };
        }
        end_if_left(&mut app);
        assert!(committing(&app).is_some(), "the commit runs in the background");
        land_jobs(&mut app);
        assert!(app.ui.transform.is_none() && app.transform_preview.is_none(), "the box ended");
        assert_eq!(frame_of(&app, placed), Some(frame.translate(8, 0)), "the dropped file stays, moved (by layer: {by_layer})");
        let st = app.session.active().unwrap();
        assert_eq!(st.history.past_len(), steps + 1, "the place and its move are one step");
        assert_eq!(st.history.undo_label(), Some(photocraft_engine::file_cmds::PLACE_EMBEDDED));
    }
}

/// #5667: New Layer while a dropped file is in Free Transform applies the transform first. When
/// the commit runs in the background a click waits for it to land, then runs (#9974): the place
/// (which takes the move into its step) and the new layer each stay their own step, in that
/// order. A script is refused instead, as it needs an answer now.
#[test]
fn new_layer_applies_the_open_transform() {
    let (mut script, ..) = moved_place();
    script.automation_input = true;
    let err = script.run("layer.new.layer", json!({})).unwrap_err();
    assert!(err.contains("Free Transform is still being applied"), "a script is refused while the commit runs: {err}");

    let (mut app, placed, frame, steps) = moved_place();
    let layers = app.session.active().unwrap().doc.layers.len();
    app.run("layer.new.layer", json!({})).unwrap();
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers, "no layer yet");
    land_jobs(&mut app);
    assert!(app.ui.transform.is_none() && app.transform_preview.is_none(), "the box ended");
    assert_eq!(frame_of(&app, placed), Some(frame.translate(8, 0)), "applied as it showed, not the original");
    let st = app.session.active().unwrap();
    assert_eq!(st.doc.layers.len(), layers + 1);
    assert_eq!(st.history.past_len(), steps + 2, "the place with its move, then New Layer");
    assert_eq!(st.history.undo_label(), Some("New Layer"));
    app.session.undo();
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers, "one undo takes back the new layer");
    assert_eq!(frame_of(&app, placed), Some(frame.translate(8, 0)), "the transform stays");
}

/// #9974: only a click waits for the commit. A control request (authorized, not automation
/// input) needs its answer now, and a second click while one waits is refused, not queued.
#[test]
fn only_one_click_waits_for_the_commit() {
    let (mut control, ..) = moved_place();
    control.session.authorize = Some(|_, _| Ok(()));
    let layers = control.session.active().unwrap().doc.layers.len();
    let err = control.run("layer.new.layer", json!({})).unwrap_err();
    assert!(err.contains("Free Transform is still being applied"), "a control request is refused: {err}");
    land_jobs(&mut control);
    assert_eq!(control.session.active().unwrap().doc.layers.len(), layers, "and nothing runs later");

    let (mut app, ..) = moved_place();
    let layers = app.session.active().unwrap().doc.layers.len();
    app.run("layer.new.layer", json!({})).unwrap();
    assert!(app.run("layer.new.layer", json!({})).is_err(), "a second click is refused");
    land_jobs(&mut app);
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers + 1, "the waiting click ran once");
}

/// #5665, the report's second case through the UI with background jobs on, as in the desktop
/// app: Free Transform on a layer, move it, then click another layer's row in the Layers panel.
#[test]
fn clicking_another_layer_row_applies_the_transform() {
    let app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let layer = app.session.active().unwrap().active_layer.unwrap();
    let mut h = harness(app, egui::vec2(1400.0, 900.0));
    h.run_steps(4);
    let before = frame_of(h.state(), layer).unwrap();
    let ctx = h.ctx.clone();
    crate::menus::invoke(h.state_mut(), &ctx, "edit.freeTransform", json!({})).unwrap();
    assert!(h.state().ui.transform.is_some(), "in Free Transform");
    move_box(h.state_mut(), 8.0, 0.0);
    h.state_mut().background_jobs = true;
    h.run_steps(2);
    let row = crate::layers_panel_nodes::row(&h, "Background").center();
    h.hover_at(row);
    h.run_steps(1);
    h.drag_at(row);
    h.run_steps(1);
    h.drop_at(row);
    for _ in 0..400 {
        h.run_steps(1);
        if h.state().ui.transform.is_none() && !h.state().session.has_jobs() {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
    assert_ne!(h.state().session.active().unwrap().active_layer, Some(layer), "the click selected the Background");
    assert!(h.state().ui.transform.is_none(), "the box ended");
    assert_eq!(frame_of(h.state(), layer), Some(before.translate(8, 0)), "the move was applied");
}

#[test]
fn transform_menu_keeps_the_requested_mode_when_a_large_preview_finishes() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 4097, "height": 4096, "background": "transparent"})).unwrap();
    app.sync_views();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint opposite corners", |doc, active| {
            let pixels = doc.layer_mut(active.unwrap()).unwrap().surface_mut().unwrap();
            for pixel in [photocraft_geom::Rect::new(0, 0, 1, 1), photocraft_geom::Rect::new(4096, 4095, 4097, 4096)] {
                pixels.fill_rect(pixel, &[1.0, 0.0, 0.0, 1.0]);
            }
            Ok(())
        })
        .unwrap();

    // The bounds trigger the worker with two painted tiles. Egui's font atlas needs a width of at least 1024.
    let ctx = app.ctx().clone();
    let mut out = ctx.run_ui(egui::RawInput { max_texture_side: Some(1024), ..Default::default() }, |_| {});
    out.textures_delta.clear();
    app.background_jobs = true;
    crate::menus::invoke(&mut app, &ctx, "edit.transform.skew", json!({})).unwrap();
    assert!(app.transform_preparing.is_some(), "the preview must be prepared asynchronously");
    assert!(app.ui.transform.is_none());

    land_jobs(&mut app);
    let transform = open(&app);
    assert_eq!(transform.session.current_mode(), TransformMode::Skew);
    assert!(transform.canvas_focus_pending, "preview completion leaves focus pending until the canvas is drawn");
    assert_eq!(transform.layer, app.session.active().unwrap().active_layer.unwrap().0);
}

#[test]
fn large_frame_start_keeps_its_box_live_while_the_preview_is_pending() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 4097, "height": 4096, "background": "transparent"})).unwrap();
    app.sync_views();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint opposite corners", |doc, active| {
            let pixels = doc.layer_mut(active.unwrap()).unwrap().surface_mut().unwrap();
            for pixel in [photocraft_geom::Rect::new(0, 0, 1, 1), photocraft_geom::Rect::new(4096, 4095, 4097, 4096)] {
                pixels.fill_rect(pixel, &[1.0, 0.0, 0.0, 1.0]);
            }
            Ok(())
        })
        .unwrap();
    app.ui.tool = Tool::Frame;
    app.ui.frame_tool.target = crate::frame_tool::Target::Content;
    app.background_jobs = true;
    app.session.set_cooperative_jobs(true);
    let ctx = app.ctx().clone();
    let mut out = ctx.run_ui(egui::RawInput { max_texture_side: Some(1024), ..Default::default() }, |_| {});
    out.textures_delta.clear();

    begin::begin_from_frame(&mut app, &ctx).unwrap();

    assert_eq!(rect_of(open(&app)), [0.0, 0.0, 4097.0, 4096.0], "the Frame press opens from source geometry immediately");
    assert!(app.ui.frame_tool.auto_transform, "release still owns the automatic Frame transform");
    assert!(matches!(app.transform_preview.as_ref().unwrap().preparation, preview::Preparation::Pending(_)));
    move_box(&mut app, 12.0, 0.0);
    let moved = corners([12.0, 0.0, 4109.0, 4096.0]);
    assert_eq!(quad_of(open(&app)), moved, "the drag updates the live transform before preparation resolves");
    preview::finish_preview(&mut app, &ctx, true);
    assert!(preview_ready(&app), "the pending composite installs after the box has responded");
    assert_eq!(rect_of(open(&app)), [0.0, 0.0, 4097.0, 4096.0], "the transform retains its source frame");
    assert_eq!(quad_of(open(&app)), moved, "preparation preserves the user's drag in the transformed corners");
}

#[test]
fn small_uncovered_frame_preview_is_ready_on_press_with_background_jobs() {
    let mut app = app_with_square(16, photocraft_geom::Rect::new(0, 0, 16, 16));
    let content = app.session.active().unwrap().active_layer.unwrap();
    app.run("layer.new.frame", json!({"layer": content.0, "x": 0, "y": 0, "width": 16, "height": 16})).unwrap();
    app.ui.tool = Tool::Frame;
    app.ui.frame_tool.target = crate::frame_tool::Target::Frame;
    app.background_jobs = true;
    app.session.set_cooperative_jobs(true);
    let ctx = app.ctx().clone();
    let mut out = ctx.run_ui(egui::RawInput { max_texture_side: Some(1024), ..Default::default() }, |_| {});
    out.textures_delta.clear();

    begin::begin_from_frame(&mut app, &ctx).unwrap();

    assert_eq!(rect_of(open(&app)), [0.0, 0.0, 16.0, 16.0]);
    assert!(app.ui.frame_tool.auto_transform);
    assert!(matches!(app.transform_preview.as_ref().unwrap().preparation, preview::Preparation::Ready));
    assert!(preview_ready(&app), "the bounded rectangular frame preview is available on press");
}

#[test]
fn small_frame_start_uses_a_large_covering_composite_in_the_background() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 4097, "height": 4096, "background": "transparent"})).unwrap();
    app.sync_views();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    let moving = app.session.active().unwrap().active_layer.unwrap();
    app.session
        .edit("paint small moving layer", |doc, active| {
            doc.layer_mut(active.unwrap()).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(8, 8, 24, 24), &[1.0, 0.0, 0.0, 1.0]);
            Ok(())
        })
        .unwrap();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    let covering = app.session.active().unwrap().active_layer.unwrap();
    app.session
        .edit("bound the covering composite", |doc, active| {
            let pixels = doc.layer_mut(active.unwrap()).unwrap().surface_mut().unwrap();
            for pixel in [photocraft_geom::Rect::new(0, 0, 1, 1), photocraft_geom::Rect::new(4096, 4095, 4097, 4096)] {
                pixels.fill_rect(pixel, &[0.0, 0.0, 1.0, 1.0]);
            }
            Ok(())
        })
        .unwrap();
    app.session.execute("layer.select", json!({"layer": moving.0})).unwrap();
    let doc = &app.session.active().unwrap().doc;
    let plan = AbovePlan::new(doc, moving);
    // The production threshold is 16 MP; only the covering composite reaches it here.
    const PREPARE_IN_BACKGROUND_PX: u64 = 16 << 20;
    assert!(plan.area() >= PREPARE_IN_BACKGROUND_PX, "the covering composite alone crosses the background threshold");
    assert!(photocraft_engine::transform_cmds::transform_frame_of(doc, &[moving]).size().area() < PREPARE_IN_BACKGROUND_PX);

    app.ui.tool = Tool::Frame;
    app.ui.frame_tool.target = crate::frame_tool::Target::Content;
    app.background_jobs = true;
    app.session.set_cooperative_jobs(true);
    let ctx = app.ctx().clone();
    let mut out = ctx.run_ui(egui::RawInput { max_texture_side: Some(1024), ..Default::default() }, |_| {});
    out.textures_delta.clear();

    begin::begin_from_frame(&mut app, &ctx).unwrap();

    assert!(app.ui.transform.is_some(), "the Frame box opens immediately");
    assert!(
        matches!(app.transform_preview.as_ref().unwrap().preparation, preview::Preparation::Pending(_)),
        "the expensive covering composite prepares asynchronously"
    );
    move_box(&mut app, 12.0, 0.0);
    let moved = corners([20.0, 8.0, 36.0, 24.0]);
    assert_eq!(quad_of(open(&app)), moved, "the Frame gesture responds before covering bounds finish");
    preview::finish_preview(&mut app, &ctx, true);
    assert!(preview_ready(&app), "the existing worker path installs the covering preview");
    assert_eq!(quad_of(open(&app)), moved, "installing the preview preserves the gesture");
    let above = app.transform_preview.as_ref().unwrap().above.as_ref().expect("covering layers remain in the preview");
    assert_eq!(above.ids, [covering]);
    assert!(above.shown.is_some(), "the covering composite remains available after asynchronous preparation");
}

#[test]
fn free_transform_nudges_before_a_drag_when_started_from_layers() {
    use craft::ui::runtime::focus;

    let app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let doc = app.session.active().unwrap();
    let layer = doc.active_layer.unwrap();
    let name = doc.doc.layer(layer).unwrap().name.clone();
    let idx = app.session.active_index().unwrap();
    let canvas = crate::canvas::document_display::CanvasHost::primary(&app, idx).canvas_id();
    let mut h = harness(app, egui::vec2(1400.0, 900.0));
    h.run_steps(4);
    let row = crate::layers_panel_nodes::row(&h, &name).center();
    crate::layers_panel_nodes::click(&mut h, row, egui::Modifiers::NONE);
    assert!(focus::focused_rec(&h.ctx).is_some() && !focus::has(&h.ctx, canvas), "the Layers click left focus outside the canvas");

    h.ctx.data_mut(|data| data.insert_temp(crate::canvas::document_display::free_transform_focus_trace_id(), true));
    crate::shortcut_dispatch::tests::tap(&mut h, egui::Key::T, egui::Modifiers::COMMAND);
    let before = quad_of(open(h.state()));
    let pending_before_arrow = open(h.state()).canvas_focus_pending;
    let focused_before_arrow = focus::focused_rec(&h.ctx).map(|record| record.stop.id);
    let canvas_had_focus = focus::has(&h.ctx, canvas);
    crate::shortcut_dispatch::tests::tap(&mut h, egui::Key::ArrowDown, egui::Modifiers::NONE);
    let after = h.state().ui.transform.as_ref().map(quad_of);
    let pending_after_arrow = h.state().ui.transform.as_ref().map(|transform| transform.canvas_focus_pending);
    let focused_after_arrow = focus::focused_rec(&h.ctx).map(|record| record.stop.id);
    let active_after_arrow = h.state().session.active().unwrap().active_layer;
    if after.is_some() {
        crate::shortcut_dispatch::tests::tap(&mut h, egui::Key::Escape, egui::Modifiers::NONE);
    }
    let cancelled = after.is_some() && h.state().ui.transform.is_none();
    eprintln!(
        "canvas={canvas:?}, focus={focused_before_arrow:?} -> {focused_after_arrow:?}, pending={pending_before_arrow} -> {pending_after_arrow:?}, quad={before:?} -> {after:?}, active={layer:?} -> {active_after_arrow:?}, Escape cancelled={cancelled}"
    );

    assert!(canvas_had_focus, "opening the transform gives the canvas the keyboard");
    for ([x, y], [moved_x, moved_y]) in before.into_iter().zip(after.expect("the arrow leaves the transform open")) {
        assert!((moved_x - x).abs() < 1e-6 && (moved_y - y - 1.0).abs() < 1e-6, "the arrow nudges the box one pixel down");
    }
    assert_eq!(active_after_arrow, Some(layer));
    assert!(cancelled, "Escape still cancels from the canvas");
}

// ---- Commit and cancel ----

#[test]
fn begin_and_commit_through_the_engine() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 64, "height": 64})).unwrap();
    app.sync_views();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint", |doc, a| {
            doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(8, 8, 24, 24), &[1.0, 0.0, 0.0, 1.0]);
            Ok(())
        })
        .unwrap();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    assert_eq!(rect_of(open(&app)), [8.0, 8.0, 24.0, 24.0]);
    scale_box(&mut app, 2.0, 2.0);
    commit(&mut app);
    let st = app.session.active().unwrap();
    let b = st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap().content_bounds();
    assert!(b.width().abs_diff(32) <= 2 && b.x0.abs_diff(0) <= 1, "{b:?}");
    assert!(app.ui.transform.is_none() && app.transform_preview.is_none());
}

/// A commit the engine refuses (here a collapsed box; a result over the pixel budget, #3773, is
/// refused the same way) shows the reason and keeps the box open, unchanged; picking another
/// tool then ends it.
#[test]
fn a_refused_commit_keeps_the_box_open() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    let (revision, steps) = (app.session.active().unwrap().revision, app.session.active().unwrap().history.past_len());
    begin(&mut app, &ctx).unwrap();
    set_quad(&mut app, [[16.0, 16.0]; 4]);
    commit(&mut app);
    assert_eq!(quad_of(open(&app)), [[16.0, 16.0]; 4], "the box stays open, as the user left it");
    assert!(app.transform_preview.is_some(), "with its preview");
    assert!(app.ui.status.contains("collapses"), "{}", app.ui.status);
    let st = app.session.active().unwrap();
    assert_eq!((st.revision, st.history.past_len()), (revision, steps), "the document was not changed");
    app.ui.tool = if app.ui.tool == Tool::Brush { Tool::Move } else { Tool::Brush };
    end_if_left(&mut app);
    assert!(app.ui.transform.is_none() && app.transform_preview.is_none(), "another tool ends it");
}

/// Image Processor must not silently export the pixels from before the visible transform.
/// Both direct commands and dialog OK preserve the box and write nothing until it is settled.
#[test]
fn image_processor_document_sources_wait_for_the_transform() {
    for source in ["current", "open"] {
        for through_dialog in [false, true] {
            for apply in [false, true] {
                let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
                let ctx = app.ctx().clone();
                let output = tempfile::tempdir().unwrap();
                begin(&mut app, &ctx).unwrap();
                move_box(&mut app, 6.0, 0.0);
                let quad = quad_of(open(&app));
                let before = app.session.active().unwrap().doc.clone();
                let revision = app.session.active().unwrap().revision;
                let history = app.session.active().unwrap().history.past_len();
                let params = json!({"source": source, "output": output.path(), "format": "png"});
                let result: Result<(), String> = if through_dialog {
                    // The menu's own dialog holds the Source row; the bare command dialog has only the engine's fields.
                    let reply = crate::menus::invoke(&mut app, &ctx, "file.scripts.imageProcessor", json!({})).unwrap();
                    let id =
                        craft::automation::dialogs::dialog_id(&app.framework.dialogs, &json!({"dialog": reply["dialog"]})).expect("the menu opened the dialog");
                    app.framework.dialogs.set_json_field(&ctx, id, "source", json!(source)).unwrap();
                    app.framework.dialogs.set_json_field(&ctx, id, "output", json!(output.path())).unwrap();
                    // The dialog picks its file types by ticking them; OK is refused while none is ticked.
                    app.framework.dialogs.set_json_field(&ctx, id, "jpeg/enabled", json!(true)).unwrap();
                    crate::dialogs::confirm(&mut app, &ctx, id)
                } else {
                    app.run("file.scripts.imageProcessor", params.clone()).map(|_| ())
                };
                assert_eq!(result.unwrap_err(), "Commit or cancel the transform first");
                assert_eq!(std::fs::read_dir(output.path()).unwrap().count(), 0);
                assert_eq!(quad_of(open(&app)), quad);
                let st = app.session.active().unwrap();
                assert!(Arc::ptr_eq(&st.doc, &before));
                assert_eq!((st.revision, st.history.past_len()), (revision, history));
                if apply {
                    commit(&mut app);
                } else {
                    cancel(&mut app);
                }
                assert!(app.ui.transform.is_none());
                let result = app.run("file.scripts.imageProcessor", params).unwrap();
                assert_eq!(result["files"].as_array().unwrap().len(), 1, "{result}");
                assert!(result["errors"].as_array().unwrap().is_empty(), "{result}");
            }
        }
    }
}

/// Folder input, including the legacy omitted source, does not read the open transform.
#[test]
fn image_processor_folder_source_keeps_working_during_a_transform() {
    for source in [None, Some("folder")] {
        let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
        let ctx = app.ctx().clone();
        let input = tempfile::tempdir().unwrap();
        let output = tempfile::tempdir().unwrap();
        app.run("file.saveACopy", json!({"path": input.path().join("source.png")})).unwrap();
        begin(&mut app, &ctx).unwrap();
        let before = app.session.active().unwrap().doc.clone();
        let mut params = json!({"input": input.path(), "output": output.path(), "format": "png"});
        if let Some(source) = source {
            params["source"] = json!(source);
        }
        let result = app.run("file.scripts.imageProcessor", params).unwrap();
        assert_eq!(result["files"].as_array().unwrap().len(), 1, "{result}");
        assert!(result["errors"].as_array().unwrap().is_empty(), "{result}");
        assert!(app.ui.transform.is_some());
        assert!(Arc::ptr_eq(&app.session.active().unwrap().doc, &before));
    }
}

/// All open documents includes a transform in another tab; Current only reads its own tab.
#[test]
fn image_processor_checks_the_transform_document_for_each_source() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    app.run("file.new", json!({"name": "Other", "width": 16, "height": 16})).unwrap();
    assert!(app.session.set_active(0));
    begin(&mut app, &ctx).unwrap();
    assert!(app.session.set_active(1));
    let output = tempfile::tempdir().unwrap();
    let result = app.run("file.scripts.imageProcessor", json!({"source": "open", "output": output.path(), "format": "png"}));
    assert_eq!(result.unwrap_err(), "Commit or cancel the transform first");
    assert_eq!(std::fs::read_dir(output.path()).unwrap().count(), 0);
    let result = app.run("file.scripts.imageProcessor", json!({"source": "current", "output": output.path(), "format": "png"})).unwrap();
    assert_eq!(result["files"].as_array().unwrap().len(), 1, "{result}");
    assert!(result["errors"].as_array().unwrap().is_empty(), "{result}");
}

/// #6737: Save for Web exports the committed document, so it is off while a box is pending.
#[test]
fn save_for_web_is_off_under_a_pending_transform() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    assert!(crate::menus::is_enabled(&app, SAVE_FOR_WEB), "enabled with no box");
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    assert!(!crate::menus::is_enabled(&app, SAVE_FOR_WEB), "off under the box");
    assert!(crate::menus::invoke(&mut app, &ctx, SAVE_FOR_WEB, json!({})).is_err(), "the dialog doesn't open");
    let path = std::env::temp_dir().join(format!("pc-web6737-{}.png", std::process::id())).to_string_lossy().into_owned();
    let r = crate::menus::invoke(&mut app, &ctx, SAVE_FOR_WEB, json!({"path": path, "format": "png24"}));
    assert!(r.is_err() && !std::path::Path::new(&path).exists(), "nor does the export run");
    assert!(app.ui.transform.is_some(), "the box stays open");
    cancel(&mut app);
    assert!(crate::menus::is_enabled(&app, SAVE_FOR_WEB), "back after the box closes");
}

/// Share exports the committed document, so, like Save for Web (#6737), it is refused while a box
/// is pending: the picture would leave out the move. Neither the menu id nor the engine command writes.
/// `menus::is_enabled` also needs an export service, which this test app has none of, so the
/// refusal is checked where it happens: `intercept`.
#[test]
fn share_is_refused_under_a_pending_transform() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    assert!(crate::transform_tool::intercept(&mut app, "file.export.shareJpg", &json!({})).is_none(), "not refused with no box");
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    assert!(matches!(crate::transform_tool::intercept(&mut app, "file.export.shareJpg", &json!({})), Some(Err(_))), "refused under the box");
    assert!(crate::menus::invoke(&mut app, &ctx, "file.export.shareJpg", json!({})).is_err(), "Share doesn't run");
    let path = std::env::temp_dir().join(format!("pc-share-{}.jpg", std::process::id())).to_string_lossy().into_owned();
    let r = app.run("file.export.share", json!({"path": path}));
    assert!(r.is_err() && !std::path::Path::new(&path).exists(), "nor does the engine command write");
    assert!(app.ui.transform.is_some(), "the box stays open");
    cancel(&mut app);
    assert!(crate::transform_tool::intercept(&mut app, "file.export.shareJpg", &json!({})).is_none(), "not refused after the box closes");
}

/// Layer › Copy CSS reads the committed document, so, as Save for Web (#6737), it is off while a
/// box is pending: the clipboard never gets the bounds from before the move. After Cancel it
/// copies the old place, after a commit the new one.
#[test]
fn copy_css_is_off_under_a_pending_transform() {
    let id = photocraft_engine::layer_css_cmds::ID;
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    let copy_css = |app: &mut PhotocraftApp| {
        let mut result = None;
        let mut out = ctx.run_ui(egui::RawInput::default(), |ui| result = Some(crate::menus::invoke(app, ui.ctx(), id, json!({}))));
        out.textures_delta.clear();
        (result.unwrap(), out.platform_output.commands)
    };
    let moved = |app: &mut PhotocraftApp| {
        let app_ctx = app.ctx().clone();
        crate::menus::invoke(app, &app_ctx, "edit.freeTransform", json!({})).unwrap();
        move_box(app, 20.0, 0.0);
    };
    assert!(crate::menus::is_enabled(&app, id), "enabled with no box");
    moved(&mut app);
    assert!(!crate::menus::is_enabled(&app, id), "off under the box");
    let (result, clipboard) = copy_css(&mut app);
    assert!(result.is_err(), "refused under the box: {result:?}");
    assert!(clipboard.is_empty(), "nothing reaches the clipboard: {clipboard:?}");
    assert!(app.ui.transform.is_some(), "the box stays open");
    cancel(&mut app);
    assert!(crate::menus::is_enabled(&app, id), "back after Cancel");
    let (result, clipboard) = copy_css(&mut app);
    let css = result.unwrap()["css"].as_str().unwrap().to_string();
    assert!(css.contains("left: 8px;"), "{css}");
    assert_eq!(clipboard, [egui::OutputCommand::CopyText(css)]);
    moved(&mut app);
    commit(&mut app);
    assert!(app.ui.transform.is_none() && crate::menus::is_enabled(&app, id), "back after the commit");
    let (result, clipboard) = copy_css(&mut app);
    let css = result.unwrap()["css"].as_str().unwrap().to_string();
    assert!(css.contains("left: 28px;"), "the moved place: {css}");
    assert_eq!(clipboard, [egui::OutputCommand::CopyText(css)]);
}

// ---- Transform a copy ----

/// #352: ⌥⌘T transforms a copy. OK leaves the original and a moved copy as one history step;
/// Cancel leaves no copy and nothing to redo; with a selection the copy holds the selected
/// pixels only.
#[test]
fn free_transform_a_copy() {
    let bounds = |app: &PhotocraftApp, i: usize| app.session.active().unwrap().doc.layers[i].surface().unwrap().content_bounds();
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    let (layers, steps) = (app.session.active().unwrap().doc.layers.len(), app.session.active().unwrap().history.past_len());
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransformCopy", json!({})).unwrap();
    assert_eq!(open(&app).made, Some(MadeLayer::Copy));
    assert!(!crate::menus::is_enabled(&app, "edit.freeTransformCopy"), "one transform at a time");
    // Esc: the copy goes too.
    cancel(&mut app);
    let st = app.session.active().unwrap();
    assert_eq!((st.doc.layers.len(), st.history.past_len()), (layers, steps));
    assert!(!st.history.can_redo(), "nothing to redo");
    // OK: original in place, a moved copy, one step.
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransformCopy", json!({})).unwrap();
    move_box(&mut app, 20.0, 0.0);
    commit(&mut app);
    let st = app.session.active().unwrap();
    assert_eq!((st.doc.layers.len(), st.history.past_len()), (layers + 1, steps + 1));
    assert_eq!(bounds(&app, layers - 1), photocraft_geom::Rect::new(8, 8, 24, 24), "the original stays");
    assert_eq!(bounds(&app, layers), photocraft_geom::Rect::new(28, 8, 44, 24), "the copy moved");
    app.session.undo();
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers, "one undo removes copy and move");
    // With a selection: Layer via Copy, so only the selected pixels are copied.
    app.run("select.rect", json!({"x": 8, "y": 8, "width": 8, "height": 16})).unwrap();
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransformCopy", json!({})).unwrap();
    assert_eq!(rect_of(open(&app)), [8.0, 8.0, 16.0, 24.0]);
    cancel(&mut app);
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers);
}

/// #4112: ⌥⌘T on a cylinder smart object, Warp mode, Enter with nothing touched: the copy
/// keeps the cylinder and stays its own step (no warp step to fold into), so one undo takes
/// back the copy and nothing before it.
#[test]
fn untouched_warp_of_a_cylinder_copy_keeps_its_own_step() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    app.run("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.run("layer.smartObjects.warp", json!({"style": "cylinder", "values": [8, 24, 24, 8, 0.3, 0.3, 0.5], "rect": [8, 8, 24, 24]})).unwrap();
    let warp = |app: &PhotocraftApp, i: usize| match &app.session.active().unwrap().doc.layers[i].content {
        photocraft_doc::LayerContent::Smart(sm) => sm.warp.as_ref().map(|w| w.style),
        _ => None,
    };
    let (layers, steps) = (app.session.active().unwrap().doc.layers.len(), app.session.active().unwrap().history.past_len());
    assert_eq!(warp(&app, layers - 1), Some(WarpStyle::Cylinder));
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransformCopy", json!({})).unwrap();
    enter_warp(&mut app, &ctx);
    assert!(open(&app).session.warp().is_some(), "Warp mode shows the cylinder");
    commit(&mut app);
    assert!(!app.ui.status_error, "{}", app.ui.status);
    let st = app.session.active().unwrap();
    assert_eq!((st.doc.layers.len(), st.history.past_len()), (layers + 1, steps + 1));
    assert_eq!(warp(&app, layers), Some(WarpStyle::Cylinder), "the copy is still a cylinder");
    app.session.undo();
    let st = app.session.active().unwrap();
    assert_eq!((st.doc.layers.len(), st.history.past_len()), (layers, steps), "one undo takes back the copy only");
    assert_eq!(warp(&app, layers - 1), Some(WarpStyle::Cylinder));
}

/// #1099: cancel, frame cleanup and a commit before the next frame all belong to the
/// original document, including after tab reordering and with shared layer IDs.
#[test]
fn cancelling_a_copy_after_switching_documents_preserves_the_active_document() {
    for reorder in [false, true] {
        for finish in [cancel, end_if_left, commit] {
            let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
            let original = app.session.active().unwrap().doc.clone();
            let steps = app.session.active().unwrap().history.past_len();
            let app_ctx = app.ctx().clone();
            begin_copy(&mut app, &app_ctx).unwrap();
            set_quad(&mut app, corners([12.0, 8.0, 28.0, 24.0]));
            // Cloning a document deliberately shares layer IDs, but gets a fresh document ID.
            let other = app.session.active().unwrap().doc.as_ref().clone();
            app.session.add_document(other, None);
            app.run("layer.new.layer", json!({})).unwrap();
            app.run("layer.new.layer", json!({})).unwrap();
            assert!(app.session.undo());
            let st = app.session.active().unwrap();
            let (doc, history, redo, revision, layer) =
                (st.doc.clone(), st.history.entries(), st.history.redo_labels().map(str::to_owned).collect::<Vec<_>>(), st.revision, st.active_layer);
            if reorder {
                app.session.move_document(0, 1);
            }
            finish(&mut app);
            assert!(app.ui.transform.is_none() && app.transform_preview.is_none());
            let st = app.session.active().unwrap();
            assert!(Arc::ptr_eq(&st.doc, &doc), "the selected document's pixels are unchanged");
            assert_eq!((st.history.entries(), st.revision, st.active_layer), (history, revision, layer));
            assert_eq!(st.history.redo_labels().collect::<Vec<_>>(), redo);
            let origin = app.session.documents().iter().find(|st| st.doc.id == original.id).unwrap();
            assert!(Arc::ptr_eq(&origin.doc, &original), "only the originating copy is undone");
            assert_eq!(origin.history.past_len(), steps);
            assert!(!origin.history.can_redo());
        }
    }
}

#[test]
fn cancelling_a_copy_after_its_document_closes_does_not_undo_another_document() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let app_ctx = app.ctx().clone();
    begin_copy(&mut app, &app_ctx).unwrap();
    app.run("file.new", json!({"width": 64, "height": 64})).unwrap();
    app.run("layer.new.layer", json!({})).unwrap();
    let doc = app.session.active().unwrap().doc.clone();
    let steps = app.session.active().unwrap().history.past_len();
    app.session.close(0);
    end_if_left(&mut app);
    let st = app.session.active().unwrap();
    assert!(Arc::ptr_eq(&st.doc, &doc));
    assert_eq!(st.history.past_len(), steps);
    assert!(app.ui.transform.is_none() && app.transform_preview.is_none());
}

#[test]
fn cancelling_an_already_undone_copy_preserves_history_and_redo() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let app_ctx = app.ctx().clone();
    begin_copy(&mut app, &app_ctx).unwrap();
    assert!(app.session.undo());
    let st = app.session.active().unwrap();
    let (doc, history, redo) = (st.doc.clone(), st.history.entries(), st.history.redo_labels().map(str::to_owned).collect::<Vec<_>>());
    end_if_left(&mut app);
    let st = app.session.active().unwrap();
    assert!(Arc::ptr_eq(&st.doc, &doc));
    assert_eq!(st.history.entries(), history);
    assert_eq!(st.history.redo_labels().collect::<Vec<_>>(), redo);
    assert!(app.ui.transform.is_none() && app.transform_preview.is_none());
}

#[test]
fn cancelling_a_copy_does_not_undo_a_later_edit() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let app_ctx = app.ctx().clone();
    begin_copy(&mut app, &app_ctx).unwrap();
    app.run("layer.new.layer", json!({})).unwrap();
    let st = app.session.active().unwrap();
    let (doc, history) = (st.doc.clone(), st.history.entries());
    cancel(&mut app);
    let st = app.session.active().unwrap();
    assert!(Arc::ptr_eq(&st.doc, &doc));
    assert_eq!(st.history.entries(), history);
}

// ---- The preview follows the document ----

/// #1384: the Layers panel's opacity, fill, visibility and blend edits to the moving layer
/// and to the others show while the box is open, and survive the commit.
#[test]
fn edits_during_a_transform_show_in_the_preview() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.ui.tool = Tool::Move;
    let bg = app.session.active().unwrap().doc.layers[0].id;
    let mut h = harness(app, egui::vec2(1200.0, 800.0));
    h.run_steps(4);
    let ctx = h.ctx.clone();
    crate::menus::invoke(h.state_mut(), &ctx, "edit.freeTransform", json!({})).unwrap();
    move_box(h.state_mut(), 20.0, 0.0);
    h.run_steps(2);
    let layer = open(h.state()).layer;
    assert_eq!(h.state().transform_preview.as_ref().unwrap().opacity, 1.0);

    h.state_mut().run("layer.setProps", json!({"layer": layer, "opacity": 0.5, "fill": 0.6, "blend": "Multiply"})).unwrap();
    h.state_mut().run("layer.setProps", json!({"layer": bg.0, "visible": false})).unwrap();
    h.run_steps(2);
    let app = h.state();
    assert!(app.ui.transform.is_some(), "the edits leave the box open");
    let pv = app.transform_preview.as_ref().unwrap();
    assert!((pv.opacity - 0.3).abs() < 1e-6, "the moving pixels take the new opacity × fill: {}", pv.opacity);
    assert!(!pv.doc.layer(bg).unwrap().visible, "the document under the box follows");
    let moving = pv.doc.layer(LayerId(layer)).unwrap();
    assert!(!moving.visible, "the moving layer stays out of the document under the box");
    assert_eq!(moving.blend, photocraft_color::BlendMode::Multiply);

    h.state_mut().run("layer.setProps", json!({"layer": layer, "visible": false})).unwrap();
    h.run_steps(2);
    assert_eq!(h.state().transform_preview.as_ref().unwrap().opacity, 0.0, "hiding the layer hides the moving pixels");
    h.state_mut().run("layer.setProps", json!({"layer": layer, "visible": true})).unwrap();

    commit(h.state_mut());
    let st = h.state().session.active().unwrap();
    let l = st.doc.layer(LayerId(layer)).unwrap();
    assert_eq!((l.opacity, l.fill_opacity, l.blend), (0.5, 0.6, photocraft_color::BlendMode::Multiply));
    assert_eq!(l.surface().unwrap().content_bounds(), photocraft_geom::Rect::new(28, 8, 44, 24));
}

/// #1384 with a selection: the pixels it leaves behind stay in the rebuilt preview without
/// the lifted ones, and take the layer's new properties.
#[test]
fn edits_during_a_selection_transform_keep_the_lifted_pixels_out() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.ui.tool = Tool::Move;
    app.session.execute("select.rect", json!({"x": 8, "y": 8, "width": 8, "height": 16})).unwrap();
    let mut h = harness(app, egui::vec2(1200.0, 800.0));
    h.run_steps(4);
    let ctx = h.ctx.clone();
    crate::menus::invoke(h.state_mut(), &ctx, "edit.freeTransform", json!({})).unwrap();
    h.run_steps(2);
    let layer = LayerId(open(h.state()).layer);
    // Alpha in the preview's copy of the layer: in the lifted half (x 8..16) and the rest (16..24).
    let left = |app: &PhotocraftApp| {
        let s = app.transform_preview.as_ref().unwrap().doc.layer(layer).unwrap().surface().unwrap().clone();
        (s.sample_channel(10, 12, 3), s.sample_channel(20, 12, 3))
    };
    assert_eq!(left(h.state()), (0.0, 1.0), "the selected half is lifted out");

    h.state_mut().run("layer.setProps", json!({"layer": layer.0, "opacity": 0.4})).unwrap();
    h.run_steps(2);
    let app = h.state();
    assert_eq!(left(app), (0.0, 1.0), "still without the lifted pixels");
    let moving = app.transform_preview.as_ref().unwrap().doc.layer(layer).unwrap();
    assert!(moving.visible && (moving.opacity - 0.4).abs() < 1e-6, "what stays behind is drawn with the new opacity");
    assert!((app.transform_preview.as_ref().unwrap().opacity - 0.4).abs() < 1e-6);
}

/// #1400: selecting another layer while transforming applies the box to the layer it was on,
/// and the next transform starts on the newly selected layer.
#[test]
fn selecting_another_layer_applies_the_transform_and_the_next_one_follows() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    let first = app.session.active().unwrap().active_layer.unwrap();
    app.run("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint", |doc, a| {
            doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(40, 40, 56, 60), &[0.0, 0.0, 1.0, 1.0]);
            Ok(())
        })
        .unwrap();
    let second = app.session.active().unwrap().active_layer.unwrap();
    app.run("layer.select", json!({"layer": first.0})).unwrap();
    app.ui.tool = Tool::Move;
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    move_box(&mut app, 20.0, 0.0);
    let steps = app.session.active().unwrap().history.past_len();
    app.run("layer.select", json!({"layer": second.0})).unwrap();
    end_if_left(&mut app);
    assert!(app.ui.transform.is_none() && app.transform_preview.is_none(), "the box left the old layer");
    let st = app.session.active().unwrap();
    assert_eq!(st.active_layer, Some(second));
    assert_eq!(st.history.past_len(), steps + 1, "applied as one step");
    let bounds = |id: LayerId| st.doc.layer(id).unwrap().surface().unwrap().content_bounds();
    assert_eq!(bounds(first), photocraft_geom::Rect::new(28, 8, 44, 24), "applied to the layer it was on");
    assert_eq!(bounds(second), photocraft_geom::Rect::new(40, 40, 56, 60), "the new layer is untouched");
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    let t = open(&app);
    assert_eq!((t.layer, rect_of(t)), (second.0, [40.0, 40.0, 56.0, 60.0]), "the next box is on the selected layer");
}

/// The bounds, in document units, of the selection's outline mapped through the open box, as the
/// ants are drawn over it; `None` while the canvas draws the selection where it is.
fn ants_bounds(app: &PhotocraftApp) -> Option<Rect> {
    let st = app.session.active().unwrap();
    let sel = st.doc.selection.as_ref().unwrap();
    // `PointMap` has no public way to apply it, so the outline goes through the box's own homography, which
    // `selection_map` is built from (tools-w28 note 5); `selection_map` itself is asserted to be present.
    let _map = super::draw::selection_map(app, st.doc.id)?;
    let t = app.ui.transform.as_ref()?;
    let h = t.session.homography()?;
    let mask = crate::canvas::outline::SurfaceMask::new(sel, st.revision, [st.doc.size.width, st.doc.size.height]);
    let mut mapped = outline(&mask, mask.content_bounds(), 1)
        .into_iter()
        .flat_map(|(a, b)| [a, b])
        .filter_map(|p| h.apply_in_front(Point::new(f64::from(p[0]), f64::from(p[1])), t.session.rect()));
    let first = mapped.next()?;
    Some(mapped.fold(Rect::from_points(first, first), |r, p| r.union_pt(p)))
}

/// The bounds of the box's corners.
fn box_bounds(quad: &[[f64; 2]; 4]) -> Rect {
    let first = Point::new(quad[0][0], quad[0][1]);
    quad.iter().fold(Rect::from_points(first, first), |r, p| r.union_pt(Point::new(p[0], p[1])))
}

fn rects_match(a: Rect, b: Rect) -> bool {
    [(a.x0, b.x0), (a.y0, b.y0), (a.x1, b.x1), (a.y1, b.y1)].iter().all(|(x, y)| (x - y).abs() <= 1e-6)
}

/// #5297: with a selection, Free Transform's box is the selection's own rectangle (wider here
/// than the pixels it holds), and the marching ants stay on the box through a move, a scale, a
/// rotation and a distort, before anything is applied. Applying leaves them there.
#[test]
fn the_box_is_the_selection_and_the_ants_follow_it() {
    let ctx = gpu_ctx();
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.run("select.rect", json!({"x": 4, "y": 4, "width": 30, "height": 26})).unwrap();
    assert_eq!(ants_bounds(&app), None, "no box open: the canvas draws them where they are");
    begin(&mut app, &ctx).unwrap();
    let rest = corners([4.0, 4.0, 34.0, 30.0]);
    assert_eq!(quad_of(open(&app)), rest, "the box is the selection, not the 16 px square in it");
    assert!(rects_match(ants_bounds(&app).unwrap(), box_bounds(&rest)), "untouched, the ants are where they were");

    let on_the_box = |app: &PhotocraftApp, what: &str| {
        let (ants, boxed) = (ants_bounds(app).unwrap(), box_bounds(&quad_of(open(app))));
        assert!(rects_match(ants, boxed), "{what}: ants {ants:?}, box {boxed:?}");
    };
    move_box(&mut app, 20.0, 10.0);
    on_the_box(&app, "moved");
    let moved = quad_of(open(&app));
    scale_box(&mut app, 0.5, 1.5);
    on_the_box(&app, "scaled");
    turn_box(&mut app, 0.6);
    on_the_box(&app, "rotated");
    app.ui.transform.as_mut().unwrap().edit_box(|b| b.quad[2] += Vec2::new(9.0, 13.0));
    on_the_box(&app, "distorted");

    // Applied as moved only: the outline is where the ants showed it.
    set_quad(&mut app, moved);
    commit(&mut app);
    assert!(app.ui.transform.is_none());
    let st = app.session.active().unwrap();
    assert_eq!(st.doc.selection.as_ref().unwrap().content_bounds(), photocraft_geom::Rect::new(24, 14, 54, 40));
    assert_eq!(st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap().content_bounds(), photocraft_geom::Rect::new(28, 18, 44, 34));
}

/// Transform Selection moves the selection outline, not a layer: selecting a layer keeps it open.
#[test]
fn selecting_another_layer_keeps_a_transform_selection_open() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    let first = app.session.active().unwrap().active_layer.unwrap();
    app.run("layer.new.layer", json!({})).unwrap();
    app.run("select.all", json!({})).unwrap();
    begin_selection(&mut app, &ctx).unwrap();
    app.run("layer.select", json!({"layer": first.0})).unwrap();
    end_if_left(&mut app);
    assert!(app.ui.transform.as_ref().is_some_and(|t| t.selection));
}

/// A Distort edge drag commits what it shows, in one undo step: the box events of the drag end on
/// the parallelogram, and the commit lands there.
#[test]
fn distort_mode_edge_drag_commits_what_it_shows_in_one_step() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let steps = app.session.active().unwrap().history.past_len();
    let q0 = *open(&app).session.state();
    // The right edge's handle, 8 px right and 8 px down.
    let by = |k: f64| Vec2::new(8.0 * k, 8.0 * k);
    let at = |k: f64| BoxState::new([q0.quad[0], q0.quad[1] + by(k), q0.quad[2] + by(k), q0.quad[3]], q0.pivot);
    box_events(&mut app, 1, &[at(0.5), at(1.0)]);
    let shown = quad_of(open(&app));
    let q = q0.quad.map(|p| [p.x, p.y]);
    assert_eq!(shown, [q[0], [q[1][0] + 8.0, q[1][1] + 8.0], [q[2][0] + 8.0, q[2][1] + 8.0], q[3]]);
    commit(&mut app);
    assert!(app.ui.transform.is_none(), "{}", app.ui.status);
    let st = app.session.active().unwrap();
    assert_eq!(st.history.past_len(), steps + 1, "one undo step");
    let s = st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap();
    let alpha = |x: i32, y: i32| {
        let mut p = [0.0f32; 4];
        s.read_pixel(x, y, &mut p);
        p[3]
    };
    // The parallelogram (8, 8) (32, 16) (32, 32) (8, 24): its slanted top and bottom edges.
    assert!(alpha(28, 22) > 0.99 && alpha(10, 20) > 0.99, "inside {} {}", alpha(28, 22), alpha(10, 20));
    assert!(alpha(28, 11) < 0.01 && alpha(10, 28) < 0.01, "outside {} {}", alpha(28, 11), alpha(10, 28));
    let b = s.content_bounds();
    // Within the resampling filter's pixel of the quad's bounds (8, 8)..(32, 32).
    assert!((7..=8).contains(&b.x0) && (7..=8).contains(&b.y0) && (32..=33).contains(&b.x1) && (32..=33).contains(&b.y1), "{b:?}");
}

/// A path box offers Warp (Photoshop's Transform Path menu has it too, #3027); a lone mask refuses
/// it.
#[test]
fn right_click_menu_offers_warp_for_a_path() {
    let words = TransformMenuWords::english();
    let warp_row = |t: &FreeTransform| {
        t.session.menu(&words).iter().find(|e| matches!(e.value(), Some(TransformChoice::Warp))).map(|e| e.is_enabled()).expect("the menu has a Warp row")
    };
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    let ctx = app.ctx().clone();
    app.session.execute("file.new", json!({"width": 64, "height": 64})).unwrap();
    app.sync_views();
    app.run("path.set", json!({"name": "work", "path": {"subpaths": [{"closed": true, "knots": [[10, 10], [30, 10], [30, 20], [10, 20]]}]}})).unwrap();
    app.ui.tool = Tool::PathSelection;
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    let t = open(&app);
    assert!(t.path.is_some(), "the box is on the path");
    assert!(t.session.allows().warp && warp_row(t), "a path can be warped");
    cancel(&mut app);

    let mut app = masked_app(false);
    app.ui.mask_target = true;
    begin(&mut app, &ctx).unwrap();
    let t = open(&app);
    assert_eq!(t.target, Some(json!("mask")));
    assert!(!t.session.allows().warp && !warp_row(t), "a lone mask is not warped");
}

// ---- Linked layers ----

fn app_with_square(size: u32, fill: photocraft_geom::Rect) -> Box<PhotocraftApp> {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": size, "height": size})).unwrap();
    app.sync_views();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint", |doc, a| {
            doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap().fill_rect(fill, &[1.0, 0.0, 0.0, 1.0]);
            Ok(())
        })
        .unwrap();
    app
}

/// `app_with_square` (A, red over 8..24) plus B (x 40..56, y 8..24) and C (x 8..24, y 40..56)
/// over it. A and B are linked; C isn't. Only A is selected, and active: (app, A, B, C).
fn linked_layers_app() -> (Box<PhotocraftApp>, LayerId, LayerId, LayerId) {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let a = app.session.active().unwrap().active_layer.unwrap();
    let add = |app: &mut PhotocraftApp, fill: photocraft_geom::Rect| {
        app.session.execute("layer.new.layer", json!({})).unwrap();
        app.session
            .edit("paint", |doc, l| {
                doc.layer_mut(l.unwrap()).unwrap().surface_mut().unwrap().fill_rect(fill, &[0.0, 0.0, 1.0, 1.0]);
                Ok(())
            })
            .unwrap();
        app.session.active().unwrap().active_layer.unwrap()
    };
    let b = add(&mut app, photocraft_geom::Rect::new(40, 8, 56, 24));
    let c = add(&mut app, photocraft_geom::Rect::new(8, 40, 24, 56));
    app.session.execute("layer.select", json!({"layer": a.0})).unwrap();
    app.session.execute("layer.select", json!({"layer": b.0, "mode": "add"})).unwrap();
    assert_eq!(app.session.execute("layer.linkLayers", json!({})).unwrap()["linked"], true);
    app.session.execute("layer.select", json!({"layer": a.0})).unwrap();
    (app, a, b, c)
}

/// #11217: ⌥⌘T on a linked layer without a selection makes no copy in the reference application
/// (measured): it frames and moves the whole link group, as Free Transform does. An unlinked
/// layer still gets its copy.
#[test]
fn free_transform_a_copy_of_a_linked_layer_boxes_the_link_group_without_a_copy() {
    let ctx = egui::Context::default();
    let (mut app, a, b, c) = linked_layers_app();
    let layers = app.session.active().unwrap().doc.layers.len();
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransformCopy", json!({})).unwrap();
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers, "no copy of a linked layer");
    let t = open(&app);
    assert_eq!(t.made, None, "nothing made to take back");
    assert_eq!(t.layers, [a.0, b.0], "the box frames the link group");
    cancel(&mut app);
    app.session.execute("layer.select", json!({"layer": c.0})).unwrap();
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransformCopy", json!({})).unwrap();
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers + 1, "an unlinked layer is copied");
    assert_eq!(open(&app).made, Some(MadeLayer::Copy));
    cancel(&mut app);
}

/// #11217: the box over one selected linked layer frames, previews and commits its whole link
/// group, as in Photoshop. It used to frame A alone; B only moved at the commit.
#[test]
fn free_transform_of_a_linked_layer_boxes_its_link_group() {
    let (mut app, a, b, c) = linked_layers_app();
    begin(&mut app, &egui::Context::default()).unwrap();
    let t = open(&app);
    assert_eq!(t.layer, a.0, "the active layer stays the session's");
    assert_eq!(t.layers, [a.0, b.0], "a box over the link group, in stack order");
    assert_eq!(rect_of(t), [8.0, 8.0, 56.0, 24.0], "framing A and B together");
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(pv.several.as_ref().is_some_and(|sv| sv.ids == [a, b]), "the preview moves both");
    // The moving pixels hold B's blue block where B is, beside A's red one: B moves with the box
    // on the canvas, not only at the commit.
    assert_eq!(moving_texel(&app, [48, 16]).0, Some(Color32::BLUE), "the linked layer's pixels are in the preview");
    assert_eq!(moving_texel(&app, [16, 16]).0, Some(Color32::RED), "and the active layer's");
    assert_eq!(moving_texel(&app, [16, 48]).0, None, "the unlinked layer is outside the moving pixels");
    move_box(&mut app, 4.0, 0.0);
    commit(&mut app);
    assert!(app.ui.transform.is_none(), "{}", app.ui.status);
    let st = app.session.active().unwrap();
    let bounds = |id: LayerId| st.doc.layer(id).unwrap().surface().unwrap().content_bounds();
    assert_eq!(bounds(a), photocraft_geom::Rect::new(12, 8, 28, 24));
    assert_eq!(bounds(b), photocraft_geom::Rect::new(44, 8, 60, 24));
    assert_eq!(bounds(c), photocraft_geom::Rect::new(8, 40, 24, 56), "an unlinked layer stays put");
}

/// #11217: a layer without linked layers still opens the one-layer box.
#[test]
fn free_transform_of_an_unlinked_layer_boxes_that_layer_alone() {
    let (mut app, _, _, c) = linked_layers_app();
    app.session.execute("layer.select", json!({"layer": c.0})).unwrap();
    begin(&mut app, &egui::Context::default()).unwrap();
    let t = open(&app);
    assert_eq!((t.layer, rect_of(t)), (c.0, [8.0, 40.0, 24.0, 56.0]));
    assert!(t.layers.is_empty(), "a one-layer session");
    assert!(app.transform_preview.as_ref().unwrap().several.is_none());
}

/// #11217 review: a layer linked to the Background opens the one-layer box: the link doesn't pull
/// the Background into the box, as the selection doesn't either (#6501).
#[test]
fn free_transform_of_a_layer_linked_to_the_background_boxes_that_layer_alone() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let a = app.session.active().unwrap().active_layer.unwrap();
    let bg = app.session.active().unwrap().doc.layers[0].id;
    app.session.execute("layer.select", json!({"layer": bg.0})).unwrap();
    app.session.execute("layer.select", json!({"layer": a.0, "mode": "add"})).unwrap();
    assert_eq!(app.session.execute("layer.linkLayers", json!({})).unwrap()["linked"], true);
    app.session.execute("layer.select", json!({"layer": a.0})).unwrap();
    let app_ctx = app.ctx().clone();
    begin(&mut app, &app_ctx).unwrap();
    let t = open(&app);
    assert_eq!((t.layer, rect_of(t)), (a.0, [8.0, 8.0, 24.0, 24.0]), "the box frames A, not the canvas-sized Background");
    assert!(t.layers.is_empty(), "a one-layer session");
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(pv.several.is_none());
    assert!(pv.doc.layer(bg).unwrap().visible, "the Background stays under the box");
}

/// #11217: a locked layer in the link group refuses the box before it opens, as a locked layer
/// among several selected ones does.
#[test]
fn a_locked_linked_layer_refuses_the_box_over_its_link_group() {
    let (mut app, a, b, _) = linked_layers_app();
    app.session.execute("layer.setProps", json!({"layer": b.0, "locks": {"position": true}})).unwrap();
    app.session.execute("layer.select", json!({"layer": a.0})).unwrap();
    assert_eq!(begin(&mut app, &egui::Context::default()), Err(LOCKED.to_string()));
    assert!(app.ui.transform.is_none() && app.transform_preview.is_none());
}

// ---- Layers over the moving one ----

/// #2439: a layer under others keeps its place in the stack while the box is open. The
/// canvas under the box shows only the layers below it; the ones over it are composited on
/// their own and drawn over the moving pixels.
#[test]
fn free_transform_keeps_the_layer_under_the_layers_over_it() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let red = app.session.active().unwrap().active_layer.unwrap();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint", |doc, a| {
            doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(16, 16, 40, 40), &[0.0, 0.0, 1.0, 1.0]);
            Ok(())
        })
        .unwrap();
    let blue = app.session.active().unwrap().active_layer.unwrap();
    let bg = app.session.active().unwrap().doc.layers[0].id;
    app.session.execute("layer.select", json!({"layer": red.0})).unwrap();
    let ctx = gpu_ctx();
    begin(&mut app, &ctx).unwrap();
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(pv.doc.layer(bg).unwrap().visible, "the layers below show under the box");
    assert!(!pv.doc.layer(blue).unwrap().visible, "the layer over it is drawn over the box instead");
    let plan = AbovePlan::new(&app.session.active().unwrap().doc, red);
    assert_eq!(plan.ids, [blue], "something covers the layer");
    assert_eq!(plan.area(), 24 * 24, "over the covering layer's frame");
    assert_eq!(plan.image(4096).expect("the composite").0.size, [24, 24]);
    cancel(&mut app);

    // The top layer: nothing to draw over it.
    app.session.execute("layer.select", json!({"layer": blue.0})).unwrap();
    begin(&mut app, &ctx).unwrap();
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(AbovePlan::new(&app.session.active().unwrap().doc, blue).image(4096).is_none());
    assert!(pv.doc.layer(red).unwrap().visible && pv.doc.layer(bg).unwrap().visible);
    cancel(&mut app);
}

/// #9387: a layer under others keeps its place in the stack when something over it blends or
/// adjusts (a PSD usually has one): the plain layers over the moving one still cover it.
#[test]
fn plain_layers_still_cover_the_moving_one_under_a_blend_or_adjustment_layer() {
    use photocraft_color::BlendMode;
    for adjustment in [false, true] {
        let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
        let red = app.session.active().unwrap().active_layer.unwrap();
        app.session.execute("layer.new.layer", json!({})).unwrap();
        app.session
            .edit("paint", |doc, a| {
                doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(16, 16, 40, 40), &[0.0, 0.0, 1.0, 1.0]);
                Ok(())
            })
            .unwrap();
        let blue = app.session.active().unwrap().active_layer.unwrap();
        let bg = app.session.active().unwrap().doc.layers[0].id;
        let top = if adjustment {
            app.session.execute("layer.newAdjustmentLayer.invert", json!({})).unwrap();
            app.session.active().unwrap().active_layer.unwrap()
        } else {
            app.session.execute("layer.new.layer", json!({})).unwrap();
            let top = app.session.active().unwrap().active_layer.unwrap();
            app.session
                .edit("blend", |doc, _| {
                    doc.layer_mut(top).unwrap().blend = BlendMode::Multiply;
                    Ok(())
                })
                .unwrap();
            top
        };
        app.session.execute("layer.select", json!({"layer": red.0})).unwrap();
        begin(&mut app, &gpu_ctx()).unwrap();
        let pv = app.transform_preview.as_ref().unwrap();
        assert!(!pv.doc.layer(blue).unwrap().visible, "adjustment={adjustment}: the plain layer is drawn over the box, not under it");
        assert!(pv.doc.layer(top).unwrap().visible, "adjustment={adjustment}: the layer that blends stays in the document under the box");
        assert!(pv.doc.layer(bg).unwrap().visible);
        let plan = AbovePlan::new(&app.session.active().unwrap().doc, red);
        assert_eq!(plan.ids, [blue], "adjustment={adjustment}: the plain layer covers the moving one");
        let (image, _) = plan.image(4096).expect("the composite of the covering layer");
        assert_eq!(image.size, [24, 24], "adjustment={adjustment}");
        let centre = image.pixels[12 * image.size[0] + 12];
        // The adjustment is composited with the layer it covers: inverted blue is yellow.
        assert_eq!(centre, if adjustment { Color32::from_rgb(255, 255, 0) } else { Color32::BLUE }, "adjustment={adjustment}");
        cancel(&mut app);
    }
}

/// #11486: the adjustment layers over the moving layer adjust its pixels in the box, as on the
/// canvas, where their masks have them; one clipped to another layer leaves them alone.
#[test]
fn adjustment_layers_over_the_moving_layer_adjust_its_preview() {
    #[derive(Debug, Clone, Copy)]
    enum Case {
        Over,
        ClippedToAnother,
        LeftHalfMasked,
    }
    for case in [Case::Over, Case::ClippedToAnother, Case::LeftHalfMasked] {
        let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
        let red = app.session.active().unwrap().active_layer.unwrap();
        if matches!(case, Case::ClippedToAnother) {
            app.session.execute("layer.new.layer", json!({})).unwrap();
        }
        app.session.execute("layer.newAdjustmentLayer.invert", json!({})).unwrap();
        let invert = app.session.active().unwrap().active_layer.unwrap();
        app.session
            .edit("adjustment", |doc, _| {
                let l = doc.layer_mut(invert).unwrap();
                match case {
                    Case::Over => {}
                    Case::ClippedToAnother => l.clipped = true,
                    Case::LeftHalfMasked => {
                        let mut mask = photocraft_doc::LayerMask::reveal_all();
                        mask.surface.fill_rect(photocraft_geom::Rect::new(0, 0, 16, 64), &[0.0]);
                        l.mask = Some(mask);
                    }
                }
                Ok(())
            })
            .unwrap();
        app.session.execute("layer.select", json!({"layer": red.0})).unwrap();
        begin(&mut app, &gpu_ctx()).unwrap();
        let (image, _) = app.transform_preview.as_ref().unwrap().textures.level_image(0).expect("the moving pixels");
        let at = |x: usize, y: usize| image.pixels[y * image.size[0] + x];
        let cyan = Color32::from_rgb(0, 255, 255);
        // Texels of the square 8,8 to 24,24: canvas x 10 is under the mask's hidden half, 20 not.
        let (left, right) = (at(2, 8), at(12, 8));
        match case {
            Case::Over => assert_eq!((left, right), (cyan, cyan), "inverted red is cyan"),
            Case::ClippedToAnother => assert_eq!((left, right), (Color32::RED, Color32::RED), "clipped to another layer"),
            Case::LeftHalfMasked => assert_eq!((left, right), (Color32::RED, cyan), "the mask hides the left half's adjustment"),
        }
        cancel(&mut app);
    }
}

/// A red layer filling a `w` by `h` RGB document, with `over` stacked over it: (document, red).
fn red_under(w: u32, h: u32, over: Vec<photocraft_doc::Layer>) -> (Document, LayerId) {
    let mut doc = Document::new("", photocraft_geom::Size::new(w, h), photocraft_doc::ColorMode::Rgb, photocraft_doc::SampleType::U8);
    let mut red = photocraft_doc::Layer::raster("red", photocraft_color::PixelFormat::RGBA8);
    red.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(0, 0, w as i32, h as i32), &[1.0, 0.0, 0.0, 1.0]);
    let id = red.id;
    doc.layers.push(red);
    doc.layers.extend(over);
    (doc, id)
}

fn invert() -> photocraft_doc::Layer {
    photocraft_doc::Layer::new("invert", LayerContent::Adjustment(photocraft_doc::Adjustment::Invert))
}

fn inversion_window(feather: f32) -> photocraft_doc::Layer {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    let mut group = Layer::group("window", vec![invert()]);
    let path = Path::new(vec![Subpath::polygon(&[(0.5, 4.0), (17.0, 4.0), (17.0, 31.0), (0.5, 31.0)])]);
    group.vector_mask = Some(VectorMask { feather, ..VectorMask::new(path) });
    group
}

fn select_red(doc: Document, red: LayerId) -> Box<PhotocraftApp> {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.add_document(doc, None);
    app.sync_views();
    app.run("layer.select", json!({"layer": red.0})).unwrap();
    app
}

fn transform_red(doc: Document, red: LayerId) -> Box<PhotocraftApp> {
    let mut app = select_red(doc, red);
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    app
}

fn moving_image(app: &PhotocraftApp) -> Arc<egui::ColorImage> {
    app.transform_preview.as_ref().unwrap().textures.level_image(0).unwrap().0
}

fn edit_above_red(app: &mut PhotocraftApp, red: LayerId, props: serde_json::Value) {
    edit_red_command(app, red, "layer.setProps", props);
}

fn edit_red_command(app: &mut PhotocraftApp, red: LayerId, command: &str, props: serde_json::Value) {
    let (session, frame) = (open(app).id, quad_of(open(app)));
    let selection = app.session.active().unwrap().doc.selection.clone();
    app.run(command, props).unwrap();
    end_if_left(app);
    follow_edits(app);
    let live = app.session.active().unwrap();
    assert_eq!(live.active_layer, Some(red));
    assert_eq!(live.selected_layers(), &[red]);
    assert!(live.doc.selection == selection);
    assert_eq!((open(app).id, quad_of(open(app))), (session, frame));
}

#[test]
fn follow_adjustment_strength_after_losing_special_coverage() {
    let group = inversion_window(1.0);
    let id = group.id;
    let (doc, red) = red_under(29, 37, vec![group]);
    let mut app = transform_red(doc, red);
    for opacity in [0.0, 0.99999, 1.0, 0.5, 0.25, 1.0] {
        edit_above_red(&mut app, red, json!({"layer":id.0, "opacity":opacity}));
        let doc = &app.session.active().unwrap().doc;
        let fresh = moving_image(&transform_red((**doc).clone(), red));
        let image = moving_image(&app);
        assert!(image.pixels == fresh.pixels, "opacity {opacity}");
        let canvas = photocraft_compose::flatten(doc).to_rgba8();
        for x in [0, 8] {
            let i = 9 * image.size[0] + x;
            assert_eq!(image.pixels[i].g(), canvas.pixels[4 * i + 1]);
        }
    }
}

#[test]
fn follow_adjustment_across_a_hidden_clipping_run() {
    for clipped in [false, true] {
        let mut hidden = photocraft_doc::Layer::raster("hidden", photocraft_color::PixelFormat::RGBA8);
        hidden.visible = false;
        hidden.clipped = clipped;
        let id = hidden.id;
        let group = inversion_window(1.0);
        let window = group.id;
        let (doc, red) = red_under(29, 37, vec![hidden, group]);
        let mut app = transform_red(doc, red);
        for next in [!clipped, clipped] {
            edit_above_red(&mut app, red, json!({"layer":id.0, "clipped":next}));
            let check = |app: &PhotocraftApp| {
                let canvas = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
                let image = moving_image(app);
                assert!(image.pixels.iter().flat_map(|p| p.to_array()).eq(canvas.pixels.iter().copied()));
                let styled = styled_composite(app, 1.0);
                assert_eq!(styled.is_some(), next);
                if let Some((shown, plan)) = styled {
                    assert_eq!(plan.scale, 1.0);
                    for (i, pixel) in image.pixels.iter().enumerate() {
                        let x = (i % image.size[0]) as i32 - plan.shown.x0;
                        let y = (i / image.size[0]) as i32 - plan.shown.y0;
                        assert_eq!(shown.pixels[y as usize * shown.size[0] + x as usize], *pixel);
                    }
                }
            };
            check(&app);
            if next {
                for opacity in [0.0, 0.99999, 1.0] {
                    edit_above_red(&mut app, red, json!({"layer":window.0, "opacity":opacity}));
                    check(&app);
                }
            }
        }
    }
}

#[test]
fn follow_adjustment_on_a_lifted_selection_in_its_original_frame() {
    for (from, to) in [(1.0_f32, 0.99999_f32), (0.99999, 1.0)] {
        let mut group = inversion_window(1.0);
        group.opacity = from;
        let id = group.id;
        let (doc, red) = red_under(29, 37, vec![group]);
        let mut app = select_red(doc, red);
        app.run("select.rect", json!({"x":0, "y":9, "width":12, "height":10})).unwrap();
        let ctx = app.ctx().clone();
        begin(&mut app, &ctx).unwrap();
        let before = moving_image(&app);
        assert_eq!(before.size, [12, 10]);
        move_box(&mut app, 0.0, 1.0);
        edit_above_red(&mut app, red, json!({"layer":id.0, "opacity":to}));
        let doc = &app.session.active().unwrap().doc;
        let fresh = moving_image(&transform_red((**doc).clone(), red));
        let selected = photocraft_compose::render(doc, photocraft_geom::Rect::new(0, 9, 12, 19)).to_rgba8();
        let image = moving_image(&app);
        assert_ne!(before.pixels[0], image.pixels[0]);
        assert!(image.pixels == fresh.pixels);
        assert!(image.pixels.iter().flat_map(|p| p.to_array()).eq(selected.pixels.iter().copied()));
        let direct = photocraft_compose::flatten(doc).to_rgba8();
        commit(&mut app);
        let shifted = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
        for (i, (old, new)) in direct.pixels.as_chunks::<4>().0.iter().zip(shifted.pixels.as_chunks::<4>().0).enumerate() {
            assert_eq!(old != new, i / 29 == 9 && i % 29 < 12);
        }
        app.run("edit.undo", json!({})).unwrap();
        assert_eq!(photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8().pixels, direct.pixels);
    }
}

#[test]
fn follow_adjustment_keeps_the_lifted_ink_when_live_pixels_change() {
    let group = inversion_window(1.0);
    let id = group.id;
    let (doc, red) = red_under(29, 37, vec![group]);
    let mut app = select_red(doc, red);
    app.run("select.rect", json!({"x":0,"y":9,"width":12,"height":10})).unwrap();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let mut expected = (*app.session.active().unwrap().doc).clone();
    expected.layer_mut(id).unwrap().opacity = 0.99999;
    let original = moving_image(&app);
    app.session
        .edit("paint behind the box", |doc, _| {
            let bounds = doc.bounds();
            doc.layer_mut(red).unwrap().surface_mut().unwrap().fill_rect(bounds, &[0.0, 1.0, 0.0, 1.0]);
            Ok(())
        })
        .unwrap();
    follow_edits(&mut app);
    assert!(Arc::ptr_eq(&original, &moving_image(&app)));
    edit_above_red(&mut app, red, json!({"layer":id.0,"opacity":0.99999}));
    let fresh = moving_image(&transform_red(expected, red));
    assert!(original.pixels != fresh.pixels);
    assert!(moving_image(&app).pixels == fresh.pixels);
}

#[test]
fn adjustment_reentry_after_hiding_or_isolating_the_group() {
    for selected in [false, true] {
        let group = inversion_window(1.0);
        let id = group.id;
        let mut hidden = inversion_window(1.0);
        hidden.visible = false;
        let other = hidden.id;
        let (doc, red) = red_under(29, 37, vec![group, hidden]);
        let mut app = select_red(doc, red);
        let area = if selected {
            app.run("select.rect", json!({"x":0,"y":9,"width":12,"height":10})).unwrap();
            photocraft_geom::Rect::new(0, 9, 12, 19)
        } else {
            app.session.active().unwrap().doc.bounds()
        };
        let ctx = app.ctx().clone();
        begin(&mut app, &ctx).unwrap();
        edit_above_red(&mut app, red, json!({"layer":id.0, "opacity":0.99999}));
        for (off, on, opacity) in [
            (json!({"layer":id.0, "visible":false}), json!({"layer":id.0, "visible":true}), 0.5),
            (json!({"layer":id.0, "fill":0.5}), json!({"layer":id.0, "fill":1.0}), 0.25),
        ] {
            edit_above_red(&mut app, red, off);
            let bare = moving_image(&app);
            let doc = &app.session.active().unwrap().doc;
            let direct = photocraft_compose::render(doc, area).to_rgba8();
            assert!(bare.pixels.iter().flat_map(|p| p.to_array()).eq(direct.pixels.iter().copied()));
            // The other group has an identical mask but never contributed.
            edit_above_red(&mut app, red, json!({"layer":other.0, "opacity":opacity}));
            assert!(Arc::ptr_eq(&bare, &moving_image(&app)));
            edit_above_red(&mut app, red, on);
            let doc = &app.session.active().unwrap().doc;
            let fresh = moving_image(&transform_red((**doc).clone(), red));
            let direct = photocraft_compose::render(doc, area).to_rgba8();
            let image = moving_image(&app);
            assert!(image.pixels != bare.pixels);
            assert!(image.pixels == fresh.pixels);
            assert!(image.pixels.iter().flat_map(|p| p.to_array()).eq(direct.pixels.iter().copied()));
        }
    }
}

#[test]
fn adjustment_reentry_through_an_empty_clipped_layer() {
    let mut empty = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
    empty.visible = false;
    let id = empty.id;
    let group = inversion_window(1.0);
    let window = group.id;
    let (doc, red) = red_under(29, 37, vec![empty, group]);
    let mut app = transform_red(doc, red);
    edit_above_red(&mut app, red, json!({"layer":window.0,"opacity":0.99999}));
    for props in [
        json!({"layer":id.0,"clipped":true}),
        json!({"layer":id.0,"visible":true}),
        json!({"layer":id.0,"visible":false}),
        json!({"layer":window.0,"visible":false}),
        json!({"layer":window.0,"visible":true}),
        json!({"layer":id.0,"clipped":false}),
    ] {
        let before = moving_image(&app);
        let inert = props["layer"] == id.0;
        edit_above_red(&mut app, red, props);
        let moving = moving_image(&app);
        let doc = &app.session.active().unwrap().doc;
        let direct = photocraft_compose::flatten(doc).to_rgba8();
        let styled = styled_composite(&app, 1.0);
        assert_eq!(styled.is_some(), doc.layer(id).unwrap().clipped);
        if let Some((shown, plan)) = styled {
            assert_eq!(plan.scale, 1.0);
            for (i, p) in direct.pixels.as_chunks::<4>().0.iter().enumerate() {
                let x = (i % moving.size[0]) as i32 - plan.shown.x0;
                let y = (i / moving.size[0]) as i32 - plan.shown.y0;
                assert_eq!(shown.pixels[y as usize * shown.size[0] + x as usize].to_array(), *p);
            }
        }
        if inert {
            assert!(Arc::ptr_eq(&before, &moving));
        }
        assert!(moving.pixels.iter().flat_map(|p| p.to_array()).eq(direct.pixels.iter().copied()));
    }
}

#[test]
fn adjusted_group_edits_after_reentry_follow_the_canvas() {
    let group = inversion_window(1.0);
    let id = group.id;
    let (doc, red) = red_under(29, 37, vec![group]);
    let set = "layer.setProps";
    let mask = "layer.vectorMask.edit";
    let hide = (set, json!({"layer":id.0,"visible":false}));
    let disable = (mask, json!({"layer":id.0,"enabled":false}));
    for selected in [false, true] {
        for edits in [
            [disable.clone(), (mask, json!({"layer":id.0,"enabled":true}))],
            [disable.clone(), hide.clone()],
            [(set, json!({"layer":id.0,"channels":[false,false,false]})), (set, json!({"layer":id.0,"channels":[true,true,true]}))],
        ] {
            let mut app = select_red(doc.clone(), red);
            let area = if selected {
                app.run("select.rect", json!({"x":0,"y":9,"width":12,"height":10})).unwrap();
                photocraft_geom::Rect::new(0, 9, 12, 19)
            } else {
                doc.bounds()
            };
            let ctx = app.ctx().clone();
            begin(&mut app, &ctx).unwrap();
            let reenter = [(set, json!({"layer":id.0,"opacity":0.99999})), hide.clone(), (set, json!({"layer":id.0,"visible":true}))];
            for (command, props) in reenter.into_iter().chain(edits) {
                let before = moving_image(&app);
                edit_red_command(&mut app, red, command, props);
                let doc = &app.session.active().unwrap().doc;
                let moving = moving_image(&app);
                let reopened = moving_image(&transform_red((**doc).clone(), red));
                let direct = photocraft_compose::render(doc, area).to_rgba8();
                assert!(moving.pixels != before.pixels);
                assert!(moving.pixels == reopened.pixels);
                assert!(moving.pixels.iter().flat_map(|p| p.to_array()).eq(direct.pixels.iter().copied()));
            }
        }
    }
}

#[test]
fn empty_clipping_run_tests_the_original_base_colours() {
    for [lo, hi] in [[128u8, 255], [0, 127], [0, 255]] {
        let empty = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        let id = empty.id;
        let group = inversion_window(1.0);
        let window = group.id;
        let (doc, red) = red_under(29, 37, vec![empty, group]);
        let mut app = select_red(doc, red);
        if lo != 0 || hi != 255 {
            app.run("layer.layerStyle.blendingOptions", json!({"layer":red.0,"blendIf":[{"channel":"red","thisLayer":[lo,hi]}]})).unwrap();
        }
        let ctx = app.ctx().clone();
        begin(&mut app, &ctx).unwrap();
        edit_above_red(&mut app, red, json!({"layer":window.0,"opacity":0.99999}));
        let before = moving_image(&app);
        edit_above_red(&mut app, red, json!({"layer":id.0,"clipped":true}));
        let doc = &app.session.active().unwrap().doc;
        let range = doc.layer(red).unwrap().blend_if.get(1)[0];
        assert_eq!((range.black, range.white), ([lo, lo], [hi, hi]));
        let direct = photocraft_compose::flatten(doc).to_rgba8();
        let (shown, plan) = styled_composite(&app, 1.0).unwrap();
        assert_eq!(plan.scale, 1.0);
        for (i, pixel) in direct.pixels.as_chunks::<4>().0.iter().enumerate() {
            let x = (i % before.size[0]) as i32 - plan.shown.x0;
            let y = (i / before.size[0]) as i32 - plan.shown.y0;
            let result = shown.pixels[y as usize * shown.size[0] + x as usize];
            assert_eq!(result.a(), pixel[3], "range {lo}..{hi}, pixel {i}");
            if range.is_full() {
                assert_eq!(result.to_array(), *pixel);
            }
        }
        edit_above_red(&mut app, red, json!({"layer":id.0,"clipped":false}));
        assert!(styled_composite(&app, 1.0).is_none());
        assert!(moving_image(&app).pixels == before.pixels);
    }
}

#[test]
fn restoring_an_adjustment_and_its_group_channels_is_order_independent() {
    for selected in [false, true] {
        let mut results = Vec::new();
        for group_first in [true, false] {
            let group = inversion_window(1.0);
            let window = group.id;
            let invert = group.children().unwrap()[0].id;
            let (doc, red) = red_under(29, 37, vec![group]);
            let mut app = select_red(doc, red);
            let area = if selected {
                app.run("select.rect", json!({"x":0,"y":9,"width":12,"height":10})).unwrap();
                photocraft_geom::Rect::new(0, 9, 12, 19)
            } else {
                app.session.active().unwrap().doc.bounds()
            };
            let ctx = app.ctx().clone();
            begin(&mut app, &ctx).unwrap();
            let mute = [
                json!({"layer":window.0,"opacity":0.99999}),
                json!({"layer":window.0,"visible":false}),
                json!({"layer":window.0,"visible":true}),
                json!({"layer":window.0,"channels":[false,false,false]}),
                json!({"layer":invert.0,"opacity":0.0}),
            ];
            let mut restore = [json!({"layer":window.0,"channels":[true,true,true]}), json!({"layer":invert.0,"opacity":1.0})];
            if !group_first {
                restore.reverse();
            }
            for props in mute.into_iter().chain(restore) {
                edit_above_red(&mut app, red, props);
                let live = &app.session.active().unwrap().doc;
                let direct = photocraft_compose::render(live, area).to_rgba8();
                let moving = moving_image(&app);
                assert!(moving.pixels.iter().flat_map(|p| p.to_array()).eq(direct.pixels.iter().copied()));
            }
            results.push(moving_image(&app));
        }
        assert!(results[0].pixels == results[1].pixels);
    }
}

#[test]
fn only_contributing_adjustments_refresh_the_moving_texture() {
    let mut group = inversion_window(1.0);
    let child = group.children().unwrap()[0].id;
    let mut hidden = invert();
    hidden.visible = false;
    let hidden_id = hidden.id;
    group.children_mut().unwrap().push(hidden);
    let below = invert();
    let below_id = below.id;
    let other = invert();
    let unrelated_id = other.id;
    let mut unrelated = photocraft_doc::Layer::group("unrelated", vec![other]);
    unrelated.visible = false;
    let (mut doc, red) = red_under(29, 37, vec![group, unrelated]);
    doc.layers.insert(0, below);
    let mut app = transform_red(doc, red);
    let initial = moving_image(&app);
    for props in [
        json!({"layer":child.0,"name":"renamed"}),
        json!({"layer":hidden_id.0,"opacity":0.75}),
        json!({"layer":below_id.0,"opacity":0.5}),
        json!({"layer":unrelated_id.0,"opacity":0.5}),
    ] {
        edit_above_red(&mut app, red, props);
        assert!(Arc::ptr_eq(&initial, &moving_image(&app)));
    }
    for props in [json!({"layer":hidden_id.0,"visible":true}), json!({"layer":child.0,"opacity":0.25}), json!({"layer":hidden_id.0,"visible":false})] {
        let before = moving_image(&app);
        edit_above_red(&mut app, red, props);
        let doc = &app.session.active().unwrap().doc;
        let moving = moving_image(&app);
        let fresh = moving_image(&transform_red((**doc).clone(), red));
        assert!(moving.pixels != before.pixels);
        assert!(moving.pixels == fresh.pixels);
    }
}

#[test]
fn an_empty_clip_tests_the_base_before_adjusting_its_colours() {
    for visible in [false, true] {
        for (opacity, channel, low) in [(0.99999, "gray", 32), (0.25, "red", 128)] {
            let mut empty = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
            empty.visible = visible;
            let member = empty.id;
            let group = inversion_window(1.0);
            let window = group.id;
            let (doc, red) = red_under(29, 37, vec![empty, group]);
            let mut app = transform_red(doc, red);
            edit_above_red(&mut app, red, json!({"layer":window.0,"opacity":0.99999}));
            edit_above_red(&mut app, red, json!({"layer":member.0,"clipped":true}));
            if opacity != 0.99999 {
                edit_above_red(&mut app, red, json!({"layer":window.0,"opacity":opacity}));
            }
            let check = |app: &PhotocraftApp, reference: Option<&egui::ColorImage>| {
                let canvas = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
                let (image, plan) = styled_composite(app, 1.0).unwrap();
                assert_eq!(plan.scale, 1.0);
                for (i, pixel) in canvas.pixels.as_chunks::<4>().0.iter().enumerate() {
                    let x = (i % 29) as i32 - plan.shown.x0;
                    let y = (i / 29) as i32 - plan.shown.y0;
                    let p = image.pixels[y as usize * image.size[0] + x as usize];
                    assert_eq!(p.a(), pixel[3]);
                    if let Some(expected) = reference {
                        assert_eq!(p, expected.pixels[i], "{channel}, visible={visible}, pixel {i}");
                    }
                    if opacity == 0.99999 && p.a() != 0 {
                        assert_eq!(p.to_array(), *pixel);
                    }
                }
            };
            // The condition passes the original red. Preserve the existing
            // preview rounding even at fractional group opacity.
            let before = moving_image(&app);
            let options = "layer.layerStyle.blendingOptions";
            edit_red_command(&mut app, red, options, json!({"layer":red.0,"blendIf":{"channel":channel,"thisLayer":[low,255]}}));
            check(&app, Some(&before));
            let held = moving_image(&app);
            edit_above_red(&mut app, red, json!({"layer":member.0,"name":"renamed"}));
            assert!(Arc::ptr_eq(&held, &moving_image(&app)));
            for end in [[0, 127], [128, 255]] {
                edit_red_command(&mut app, red, options, json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":end}}));
                check(&app, (end[0] != 0).then_some(&before));
            }
            for enabled in [false, true] {
                edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":window.0,"enabled":enabled}));
                check(&app, enabled.then_some(&before));
            }
            edit_red_command(&mut app, red, options, json!({"layer":red.0,"blendIf":null}));
            check(&app, Some(&before));
            edit_above_red(&mut app, red, json!({"layer":member.0,"clipped":false}));
            assert!(styled_composite(&app, 1.0).is_none());
            assert!(moving_image(&app).pixels == before.pixels);
        }
    }
}

fn check_outer_adjustments(selected: bool, clip: bool) {
    let window = inversion_window(1.0);
    let inner = window.id;
    let sibling = invert();
    let other = sibling.id;
    let outer = photocraft_doc::Layer::group("outer", vec![window, sibling]);
    let parent = outer.id;
    let mut over = vec![outer];
    let mut empty = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
    empty.visible = false;
    let member = empty.id;
    if clip {
        over.insert(0, empty);
    }
    let (doc, red) = red_under(29, 37, over);
    let mut app = select_red(doc, red);
    let area = if selected {
        app.run("select.rect", json!({"x":0,"y":9,"width":12,"height":10})).unwrap();
        photocraft_geom::Rect::new(0, 9, 12, 19)
    } else {
        app.session.active().unwrap().doc.bounds()
    };
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let mut steps = vec![json!({"layer":inner.0,"opacity":0.99999}), json!({"layer":inner.0,"visible":false}), json!({"layer":inner.0,"visible":true})];
    if clip {
        steps.push(json!({"layer":member.0,"clipped":true}));
    }
    steps.push(json!({"layer":inner.0,"channels":[false,false,false]}));
    if clip {
        steps.push(json!({"layer":member.0,"clipped":false}));
    } else {
        steps.extend([json!({"layer":parent.0,"visible":false}), json!({"layer":parent.0,"visible":true})]);
    }
    steps.extend([json!({"layer":other.0,"opacity":0.0}), json!({"layer":other.0,"opacity":1.0})]);
    for props in steps {
        edit_above_red(&mut app, red, props);
        let doc = &app.session.active().unwrap().doc;
        let canvas = photocraft_compose::flatten(doc).to_rgba8();
        let moving = moving_image(&app);
        let styled = styled_composite(&app, 1.0);
        assert_eq!(styled.is_some(), clip && doc.layer(member).unwrap().clipped);
        for y in area.y0..area.y1 {
            for x in area.x0..area.x1 {
                let p = canvas.pixels.as_chunks::<4>().0[(y * 29 + x) as usize];
                let i = (y - area.y0) as usize * moving.size[0] + (x - area.x0) as usize;
                assert_eq!(moving.pixels[i].to_array(), p);
                if let Some((image, plan)) = &styled {
                    assert_eq!(plan.scale, 1.0);
                    let k = (y - plan.shown.y0) as usize * image.size[0] + (x - plan.shown.x0) as usize;
                    assert_eq!(image.pixels[k].to_array(), p);
                }
            }
        }
    }
}

#[test]
fn muting_a_nested_group_keeps_the_outer_adjustments_live() {
    check_outer_adjustments(false, false);
    check_outer_adjustments(true, false);
}

#[test]
fn muting_a_nested_group_keeps_sibling_adjustments_on_an_empty_clip() {
    check_outer_adjustments(false, true);
}

fn conditional_base(masked: bool, edge: bool) -> (Box<PhotocraftApp>, LayerId) {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    let empty = Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
    let member = empty.id;
    let group = inversion_window(1.0);
    let window = group.id;
    let (mut doc, red) = red_under(29, 37, vec![empty, group]);
    let base = doc.layer_mut(red).unwrap();
    if masked {
        let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14., 0.), (14., 37.), (0., 37.)])]);
        base.vector_mask = Some(VectorMask { enabled: false, ..VectorMask::new(path) });
    }
    if edge {
        base.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(24, 0, 29, 37), &[0., 0., 0., 1.]);
    }
    let mut app = transform_red(doc, red);
    edit_above_red(&mut app, red, json!({"layer":window.0,"opacity":0.99999}));
    edit_above_red(&mut app, red, json!({"layer":member.0,"clipped":true}));
    let range = if edge { [32, 224] } else { [128, 255] };
    edit_red_command(&mut app, red, "layer.layerStyle.blendingOptions", json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":range}}));
    (app, red)
}

fn styled_on_canvas(app: &PhotocraftApp) -> Vec<[u8; 4]> {
    let (image, plan) = styled_composite(app, 1.).unwrap();
    assert_eq!(plan.scale, 1.);
    let mut pixels = Vec::new();
    let bounds = app.session.active().unwrap().doc.bounds();
    for y in bounds.y0..bounds.y1 {
        for x in bounds.x0..bounds.x1 {
            let shown = plan.shown;
            pixels.push(if x >= shown.x0 && y >= shown.y0 && x < shown.x1 && y < shown.y1 {
                image.pixels[(y - shown.y0) as usize * image.size[0] + (x - shown.x0) as usize].to_array()
            } else {
                [0; 4]
            });
        }
    }
    pixels
}

#[test]
fn a_linked_base_mask_cannot_stick_after_a_range_edit_at_zero_opacity() {
    for change in [true, false] {
        let (mut app, red) = conditional_base(true, false);
        let original = styled_on_canvas(&app);
        edit_above_red(&mut app, red, json!({"layer":red.0,"opacity":0.0}));
        edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":red.0,"enabled":true}));
        if change {
            edit_red_command(&mut app, red, "layer.layerStyle.blendingOptions", json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":[129,255]}}));
        }
        edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":red.0,"enabled":false}));
        edit_above_red(&mut app, red, json!({"layer":red.0,"opacity":1.0}));
        let canvas = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
        let shown = styled_on_canvas(&app);
        assert!(shown == original);
        assert!(shown == canvas.pixels.as_chunks::<4>().0);
        for edit in [
            json!({"layer":red.0,"enabled":true}),
            json!({"layer":red.0,"path":{"subpaths":[{"closed":true,"knots":[[0,0],[8,0],[8,37],[0,37]]}]}}),
            json!({"layer":red.0,"enabled":false}),
        ] {
            edit_red_command(&mut app, red, "layer.vectorMask.edit", edit);
            let canvas = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
            assert!(styled_on_canvas(&app) == canvas.pixels.as_chunks::<4>().0);
        }
    }
}

#[test]
fn a_clipped_base_tests_resampled_colours_before_stationary_adjustments() {
    for (edge, dx) in [(true, 0.5), (false, 17.)] {
        let (mut app, red) = conditional_base(false, edge);
        let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
        let before = app.session.active().unwrap().doc.clone();
        let mut reopened = transform_red((*before).clone(), red);
        let _ = reopened.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
        move_box(&mut reopened, dx, 0.);
        move_box(&mut app, dx, 0.);
        assert!(open(&app).session.interpolation() == Interpolation::Bilinear);
        let shown = styled_on_canvas(&app);
        assert!(shown == styled_on_canvas(&reopened));
        commit(&mut app);
        assert!(app.ui.transform.is_none());
        let canvas = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
        app.run("edit.undo", json!({})).unwrap();
        let st = app.session.active().unwrap();
        assert!(st.doc.layers == before.layers && st.doc.selection == before.selection);
        assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == photocraft_compose::flatten(&before).to_rgba8().pixels);
        assert_eq!(st.selected_layers(), &[red]);
        for (a, b) in shown.iter().zip(canvas.pixels.as_chunks::<4>().0) {
            assert_eq!(a, b);
        }
    }
}

#[test]
fn a_visible_clipping_member_and_its_base_share_the_outer_adjustment() {
    let group = inversion_window(1.0);
    let window = group.id;
    let outer = photocraft_doc::Layer::group("outer", vec![group, invert()]);
    let mut member = photocraft_doc::Layer::raster("member", photocraft_color::PixelFormat::RGBA8);
    member.visible = false;
    member.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(25, 9, 26, 10), &[0., 1., 0., 1.]);
    let id = member.id;
    let (doc, red) = red_under(29, 37, vec![member, outer]);
    let mut app = transform_red(doc, red);
    edit_above_red(&mut app, red, json!({"layer":window.0,"visible":false}));
    for visible in [true, false, true] {
        edit_above_red(&mut app, red, json!({"layer":id.0,"visible":visible,"clipped":true}));
        let doc = &app.session.active().unwrap().doc;
        let direct = photocraft_compose::flatten(doc).to_rgba8();
        let shown = styled_on_canvas(&app);
        assert!(shown == styled_on_canvas(&transform_red((**doc).clone(), red)));
        for (pixel, expected) in shown.iter().zip(direct.pixels.as_chunks::<4>().0) {
            assert_eq!(pixel, expected);
        }
    }
}

#[test]
fn unlinking_a_base_mask_keeps_its_coverage_in_document_space() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    for pixel in [false, true] {
        let empty = Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        let member = empty.id;
        let group = inversion_window(1.0);
        let window = group.id;
        let (mut doc, red) = red_under(29, 37, vec![empty, group]);
        let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
        doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { enabled: false, ..VectorMask::new(path) });
        let mut app = select_red(doc, red);
        if pixel {
            app.run("layer.layerMask.revealAll", json!({"layer":red.0})).unwrap();
        }
        let ctx = app.ctx().clone();
        begin(&mut app, &ctx).unwrap();
        edit_above_red(&mut app, red, json!({"layer":window.0,"opacity":0.99999}));
        edit_above_red(&mut app, red, json!({"layer":member.0,"clipped":true}));
        let range = |app: &mut PhotocraftApp, cut: u8| {
            edit_red_command(app, red, "layer.layerStyle.blendingOptions", json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":[cut,255]}}))
        };
        range(&mut app, 128);
        edit_above_red(&mut app, red, json!({"layer":red.0,"opacity":0.0}));
        edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":red.0,"enabled":true}));
        range(&mut app, 129);
        let command = if pixel { "layer.layerMask.linked" } else { "layer.vectorMask.edit" };
        for linked in [false, true] {
            edit_red_command(&mut app, red, command, json!({"layer":red.0,"linked":linked}));
            if !linked {
                edit_above_red(&mut app, red, json!({"layer":red.0,"opacity":1.0}));
            }
            let doc = &app.session.active().unwrap().doc;
            let canvas = photocraft_compose::flatten(doc).to_rgba8();
            let shown = styled_on_canvas(&app);
            let right = moving_image(&app).pixels[9 * 29 + 25].a();
            assert_eq!(right == 0, pixel || linked);
            for (p, c) in shown.iter().zip(canvas.pixels.as_chunks::<4>().0) {
                assert_eq!(*p, Color32::from_rgba_unmultiplied(c[0], c[1], c[2], c[3]).to_array());
            }
            assert!(shown == styled_on_canvas(&transform_red((**doc).clone(), red)));
        }
    }
}

#[test]
fn only_the_linked_base_mask_moves_with_the_clipping_group() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
    for linked in [false, true] {
        let empty = Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        let member = empty.id;
        let group = inversion_window(1.0);
        let window = group.id;
        let (mut doc, red) = red_under(29, 37, vec![empty, group]);
        doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask::new(path.clone()));
        let mut app = transform_red(doc, red);
        let (session, frame) = (open(&app).id, quad_of(open(&app)));
        edit_above_red(&mut app, red, json!({"layer":window.0,"opacity":0.99999}));
        edit_above_red(&mut app, red, json!({"layer":member.0,"clipped":true}));
        edit_red_command(&mut app, red, "layer.layerStyle.blendingOptions", json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":[129,255]}}));
        if !linked {
            edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":red.0,"linked":false}));
        }
        let before = app.session.active().unwrap().doc.clone();
        let original = before.layer(red).unwrap();
        assert!(original.mask.is_none() && before.selection.is_none());
        let v = original.vector_mask.as_ref().unwrap();
        assert!(v.enabled && v.linked == linked && v.path == path);
        assert_eq!(before.layer(window).unwrap().opacity, 0.99999);
        assert!(before.layer(member).unwrap().clipped);
        assert_eq!(original.blend_if.get(1)[0].black, [129, 129]);
        let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
        move_box(&mut app, 3., 0.);
        end_if_left(&mut app);
        follow_edits(&mut app);
        let t = open(&app);
        assert_eq!(t.id, session);
        assert!(t.layer == red.0 && t.layers.is_empty() && t.target.is_none() && !t.selection && t.path.is_none());
        assert!(t.session.interpolation() == Interpolation::Bilinear);
        assert_eq!(quad_of(t), frame.map(|[x, y]| [x + 3., y]));
        let transform = super::begin::rect_to_quad_affine(rect_of(t), quad_of(t)).unwrap();
        assert_eq!(transform.m, photocraft_geom::Affine::translate(3., 0.).m);
        let shown = styled_on_canvas(&app);
        commit(&mut app);
        assert!(app.ui.transform.is_none());
        let st = app.session.active().unwrap();
        assert_eq!(st.selected_layers(), &[red]);
        let moved = st.doc.layer(red).unwrap().vector_mask.as_ref().unwrap();
        assert!(moved.enabled && moved.linked == linked);
        assert_eq!(moved.path, if linked { path.transform(&transform) } else { path.clone() });
        let canvas = photocraft_compose::flatten(&st.doc).to_rgba8();
        app.run("edit.undo", json!({})).unwrap();
        let st = app.session.active().unwrap();
        assert!(st.doc.layers == before.layers && st.doc.selection == before.selection);
        assert_eq!(st.active_layer, Some(red));
        assert_eq!(st.selected_layers(), &[red]);
        assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == photocraft_compose::flatten(&before).to_rgba8().pixels);
        for (p, c) in shown.iter().zip(canvas.pixels.as_chunks::<4>().0) {
            assert_eq!(*p, Color32::from_rgba_unmultiplied(c[0], c[1], c[2], c[3]).to_array());
        }
    }
}

#[test]
fn a_clipping_base_follows_mask_link_and_enable_changes() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    for linked in [true, false] {
        let mut member = Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        member.visible = false;
        member.clipped = true;
        let mut top = Layer::raster("above", photocraft_color::PixelFormat::RGBA8);
        top.visible = false;
        let id = top.id;
        let (mut doc, red) = red_under(29, 37, vec![member, top]);
        let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
        doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { enabled: linked, linked, ..VectorMask::new(path) });
        let mut app = transform_red(doc, red);
        let mask = "layer.vectorMask.edit";
        let edits = if linked {
            vec![(mask, json!({"layer":red.0, "linked":false})), ("layer.setProps", json!({"layer":id.0, "visible":true}))]
        } else {
            vec![(mask, json!({"layer":red.0,"enabled":true})), (mask, json!({"layer":red.0,"linked":true})), (mask, json!({"layer":red.0,"enabled":false}))]
        };
        for (command, edit) in edits {
            edit_red_command(&mut app, red, command, edit);
            let doc = &app.session.active().unwrap().doc;
            let canvas = photocraft_compose::flatten(doc).to_rgba8();
            let shown = styled_on_canvas(&app);
            for (p, c) in shown.iter().zip(canvas.pixels.as_chunks::<4>().0) {
                let pixel = Color32::from_rgba_premultiplied(p[0], p[1], p[2], p[3]);
                assert_eq!(pixel.to_srgba_unmultiplied(), *c);
                assert_eq!(pixel, Color32::from_rgba_unmultiplied(c[0], c[1], c[2], c[3]));
            }
            assert!(shown == styled_on_canvas(&transform_red((**doc).clone(), red)));
        }
    }
}

#[test]
fn a_masked_adjustment_stays_in_place_over_an_empty_clipping_group() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    for masked in [true, false] {
        let mut member = Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        member.clipped = true;
        let mut adjustment = invert();
        if masked {
            let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (12., 0.), (12., 37.), (0., 37.)])]);
            adjustment.vector_mask = Some(VectorMask::new(path));
        }
        let (doc, red) = red_under(29, 37, vec![member, adjustment]);
        let mut app = transform_red(doc, red);
        let before = app.session.active().unwrap().doc.clone();
        let original = photocraft_compose::flatten(&before).to_rgba8();
        assert!(styled_on_canvas(&app) == original.pixels.as_chunks::<4>().0);
        let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
        move_box(&mut app, 17., 0.);
        end_if_left(&mut app);
        follow_edits(&mut app);
        let shown = styled_on_canvas(&app);
        commit(&mut app);
        assert!(app.ui.transform.is_none());
        let canvas = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
        app.run("edit.undo", json!({})).unwrap();
        let st = app.session.active().unwrap();
        assert!(st.doc.layers == before.layers && st.doc.selection == before.selection);
        assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == original.pixels);
        assert_eq!(st.selected_layers(), &[red]);
        for (p, c) in shown.iter().zip(canvas.pixels.as_chunks::<4>().0) {
            assert_eq!(p, c);
        }
    }
}

/// Read the texture actually submitted by the warp, matching its upload by
/// ID. The unedited mesh must cover every centre with the corresponding UV.
fn unmoved_mesh_pixels(app: &mut PhotocraftApp) -> Vec<[u8; 4]> {
    use craft::ui::canvas::{Canvas, canvas_space};
    use craft::ui::contract::ShowContainer;
    let ctx = app.ctx().clone();
    PhotocraftApp::setup_context(&ctx, Default::default());
    let doc = app.session.active().unwrap().doc.id;
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(pv.ready() && pv.above.as_ref().is_none_or(|a| a.frame().is_none()));
    assert!(photocraft_compose::flatten(&pv.doc).to_rgba8().pixels.as_chunks::<4>().0.iter().all(|p| p[3] == 0));
    assert!(super::draw::preview_display(app, &ctx).is_none());
    let mut picture = Vec::new();
    let room = egui::Rect::from_min_size(egui::pos2(32., 48.), egui::vec2(129., 137.));
    let view = craft::behavior::CanvasView::new(room, Point::new(14.5, 18.5), 1.);
    let mut rect = egui::Rect::NOTHING;
    let mut uploaded = std::collections::HashMap::new();
    for _ in 0..3 {
        let mut pass =
            ctx.run_ui(egui::RawInput { screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(400., 300.))), ..Default::default() }, |ui| {
                Canvas::new("Transform").view(view).show_at(ui, room, |ui, body| {
                    let Some(space) = canvas_space(&body.env) else { return };
                    rect = egui::Rect::from_min_max(space.view.to_screen(Point::new(0., 0.)), space.view.to_screen(Point::new(29., 37.)));
                    assert!(ui.clip_rect().contains_rect(rect));
                    assert_eq!(rect.size(), egui::vec2(29., 37.));
                    let shown = show_in_canvas(app, ui, body.rect, 0., doc);
                    assert!(shown.shown);
                    picture = shown.picture;
                });
            });
        for (&id, changes) in &pass.textures_delta.set {
            if let Some(delta) = changes.last().filter(|d| d.pos.is_none()) {
                let egui::ImageData::Color(image) = &delta.image;
                uploaded.insert(id, image.clone());
            }
        }
        pass.textures_delta.clear();
        if !picture.is_empty() {
            break;
        }
    }
    let mut meshes = Vec::new();
    fn collect<'a>(shape: &'a egui::Shape, clip: egui::Rect, out: &mut Vec<(&'a egui::Mesh, egui::Rect)>) {
        match shape {
            egui::Shape::PaintChunk(chunk) => {
                for item in chunk.iter() {
                    collect(&item.shape, clip.intersect(item.clip_rect), out)
                }
            }
            egui::Shape::Vec(list) => {
                for s in list {
                    collect(s, clip, out)
                }
            }
            egui::Shape::Mesh(m) => out.push((m, clip)),
            egui::Shape::Noop => {}
            _ => panic!("non-mesh picture"),
        }
    }
    for s in &picture {
        collect(s, rect, &mut meshes);
    }
    eprintln!("mesh n={} uploads={:?}", meshes.len(), uploaded.keys().collect::<Vec<_>>());
    assert_eq!(meshes.len(), 1);
    let (mesh, clip) = meshes[0];
    let image = uploaded.get(&mesh.texture_id).unwrap();
    eprintln!(
        "mesh id={:?} vertices={} triangles={} extent={:?} texture={:?} first={:?} last={:?} clip={clip:?}",
        mesh.texture_id,
        mesh.vertices.len(),
        mesh.indices.len() / 3,
        mesh.calc_bounds(),
        image.size,
        mesh.vertices.first(),
        mesh.vertices.last()
    );
    assert!(mesh.vertices.iter().all(|v| v.color == egui::Color32::WHITE));
    assert_eq!(image.size, [29, 37]);
    let mut hits = vec![None; 29 * 37];
    let mut max_d = 0.0f32;
    for tri in mesh.indices.as_chunks::<3>().0 {
        let [a, b, c] = tri.map(|i| mesh.vertices[i as usize]);
        let cross = |u: egui::Vec2, v: egui::Vec2| u.x * v.y - u.y * v.x;
        let det = cross(b.pos - a.pos, c.pos - a.pos);
        if det == 0. {
            continue;
        }
        for (i, hit) in hits.iter_mut().enumerate() {
            let p = rect.min + egui::vec2((i % 29) as f32 + 0.5, (i / 29) as f32 + 0.5);
            if !clip.contains(p) {
                continue;
            }
            let s = cross(p - a.pos, c.pos - a.pos) / det;
            let t = cross(b.pos - a.pos, p - a.pos) / det;
            if s >= 0. && t >= 0. && s + t <= 1. {
                let uv = a.uv + (b.uv - a.uv) * s + (c.uv - a.uv) * t;
                let d = egui::vec2(uv.x * 29., uv.y * 37.);
                max_d = max_d.max((d - (p - rect.min)).length());
                let index = d.y.floor() as usize * 29 + d.x.floor() as usize;
                assert_eq!(index, i);
                *hit = Some(image.pixels[index].to_array());
            }
        }
    }
    eprintln!("samples covered={} max_uv_error={max_d}", hits.iter().flatten().count());
    assert!(max_d * 255. * 2. < 0.5, "no half-level bilinear shift");
    hits.into_iter().map(Option::unwrap).collect()
}
#[test]
fn warp_draws_the_conditioned_clipping_base_and_returns_to_the_box() {
    for range in [[0, 127], [128, 255]] {
        let empty = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        let member = empty.id;
        let g = inversion_window(1.);
        let group = g.id;
        let (doc, red) = red_under(29, 37, vec![empty, g]);
        let mut app = transform_red(doc, red);
        edit_above_red(&mut app, red, json!({"layer":group.0,"opacity":0.99999}));
        edit_above_red(&mut app, red, json!({"layer":member.0,"clipped":true}));
        edit_red_command(&mut app, red, "layer.layerStyle.blendingOptions", json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":range}}));
        let d = app.session.active().unwrap().doc.clone();
        let canvas = photocraft_compose::flatten(&d).to_rgba8();
        let mut fresh = transform_red((*d).clone(), red);
        for a in [&mut app, &mut fresh] {
            let ctx = a.ctx().clone();
            let expected = (open(a).id, quad_of(open(a)));
            let rev = a.session.active().unwrap().revision;
            let held = moving_image(a);
            assert!(styled_on_canvas(a) == canvas.pixels.as_chunks::<4>().0);
            crate::menus::invoke(a, &ctx, "edit.transform.warp", json!({})).unwrap();
            end_if_left(a);
            follow_edits(a);
            assert!(open(a).session.warp().is_some() && styled_composite(a, 1.).is_none());
            let shown = unmoved_mesh_pixels(a);
            assert_eq!((open(a).id, quad_of(open(a))), expected);
            assert_eq!(a.session.active().unwrap().selected_layers(), &[red]);
            a.run("edit.undo", json!({})).unwrap();
            end_if_left(a);
            follow_edits(a);
            assert!(open(a).session.warp().is_none());
            assert_eq!((open(a).id, quad_of(open(a))), expected);
            assert_eq!(a.session.active().unwrap().revision, rev);
            assert!(Arc::ptr_eq(&moving_image(a), &held));
            assert!(styled_on_canvas(a) == canvas.pixels.as_chunks::<4>().0);
            for (p, c) in shown.iter().zip(canvas.pixels.as_chunks::<4>().0) {
                assert_eq!(p, c);
            }
        }
    }
}

#[test]
fn warp_keeps_a_standalone_adjustment_above_an_empty_clip() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    let mut mismatches = Vec::new();
    for case in ["vector", "white", "none"] {
        let mut e = Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        e.clipped = true;
        let member = e.id;
        let mut layers = vec![e];
        if case == "vector" {
            let mut i = invert();
            i.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(0., 0.), (12., 0.), (12., 37.), (0., 37.)])])));
            layers.push(i);
        }
        let (doc, red) = red_under(29, 37, layers);
        let mut app = select_red(doc, member);
        if case != "vector" {
            app.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
            let m = app.session.active().unwrap().doc.layers[2].mask.as_ref().unwrap();
            assert!(m.enabled && (0..37).all(|y| (0..29).all(|x| m.value(x, y) == 1.)));
            if case == "none" {
                app.run("layer.layerMask.delete", json!({})).unwrap();
            }
        }
        app.run("layer.select", json!({"layer":red.0})).unwrap();
        let st = app.session.active().unwrap();
        let layers = &st.doc.layers;
        let adj = &layers[2];
        assert_eq!(layers.len(), 3);
        assert_eq!((layers[0].id, layers[1].id), (red, member));
        assert!(layers[1].visible && layers[1].clipped && layers[1].surface().unwrap().content_bounds().is_empty());
        assert!(matches!(adj.content, LayerContent::Adjustment(photocraft_doc::Adjustment::Invert)) && adj.visible && !adj.clipped);
        assert_eq!(adj.mask.is_some(), case == "white");
        assert_eq!(adj.vector_mask.as_ref().is_some_and(|v| v.enabled), case == "vector");
        eprintln!("mode={case} bottom to top {:?} {:?} {:?} pixel={} vector={}", red, member, adj.id, adj.mask.is_some(), adj.vector_mask.is_some());
        let canvas = photocraft_compose::flatten(&st.doc).to_rgba8();
        let rev = st.revision;
        let ctx = app.ctx().clone();
        crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
        end_if_left(&mut app);
        follow_edits(&mut app);
        let expected = (open(&app).id, quad_of(open(&app)));
        let initial = styled_on_canvas(&app);
        crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
        end_if_left(&mut app);
        follow_edits(&mut app);
        assert!(open(&app).session.warp().is_some());
        assert_eq!((open(&app).id, quad_of(open(&app))), expected);
        let warp = unmoved_mesh_pixels(&mut app);
        app.run("edit.undo", json!({})).unwrap();
        end_if_left(&mut app);
        follow_edits(&mut app);
        assert!(open(&app).session.warp().is_none());
        assert_eq!((open(&app).id, quad_of(open(&app))), expected);
        assert_eq!(app.session.active().unwrap().revision, rev);
        assert_eq!(app.session.active().unwrap().selected_layers(), &[red]);
        for (phase, pix) in [("box", initial), ("warp", warp), ("undo", styled_on_canvas(&app))] {
            let mut delta = [0; 2];
            for (p, c) in pix.iter().zip(canvas.pixels.as_chunks::<4>().0) {
                delta[0] += usize::from(p[..3] != c[..3]);
                delta[1] += usize::from(p[3] != c[3]);
            }
            eprintln!(
                "{case} {phase} at 8,25={:?} doc={:?} RGB,A={delta:?}",
                [8, 25].map(|x| pix[9 * 29 + x]),
                [8, 25].map(|x| canvas.pixels.as_chunks::<4>().0[9 * 29 + x])
            );
            if delta != [0, 0] {
                mismatches.push((case, phase, delta));
            }
        }
    }
    assert!(mismatches.is_empty(), "{mismatches:?}");
}

#[test]
fn fractional_group_coverage_stays_precise_on_the_original_grid() {
    for visible in [false, true] {
        let mut empty = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        empty.visible = visible;
        let member = empty.id;
        let g = inversion_window(1.);
        let group = g.id;
        let (doc, red) = red_under(29, 37, vec![empty, g]);
        let mut app = transform_red(doc, red);
        let props = "layer.setProps";
        let blend = "layer.layerStyle.blendingOptions";
        let mask = "layer.vectorMask.edit";
        let high = json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":[128,255]}});
        for (command, edit) in [
            (props, json!({"layer":group.0,"opacity":0.99999})),
            (props, json!({"layer":member.0,"clipped":true})),
            (props, json!({"layer":group.0,"opacity":0.25})),
            (blend, high.clone()),
            (blend, json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":[0,127]}})),
            (blend, high),
            (mask, json!({"layer":group.0,"enabled":false})),
            (mask, json!({"layer":group.0,"enabled":true})),
            (blend, json!({"layer":red.0,"blendIf":null})),
            (props, json!({"layer":member.0,"clipped":false})),
        ] {
            edit_red_command(&mut app, red, command, edit);
            let d = &app.session.active().unwrap().doc;
            let direct = photocraft_compose::flatten(d).to_rgba8();
            let fresh = transform_red((**d).clone(), red);
            for shown in [&*app, &*fresh] {
                let pixels =
                    if d.layer(member).unwrap().clipped { styled_on_canvas(shown) } else { moving_image(shown).pixels.iter().map(|p| p.to_array()).collect() };
                let expected = direct.pixels.as_chunks::<4>().0;
                assert_eq!(pixels.len(), expected.len());
                for (actual, pixel) in pixels.iter().zip(expected) {
                    assert_eq!(actual, pixel);
                }
            }
        }
    }
}

#[test]
fn entering_and_leaving_a_plain_clip_respects_base_masks_and_adjustments() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    for adjusted in [false, true] {
        let mut e = Layer::raster("member", photocraft_color::PixelFormat::RGBA8);
        let mut top = Layer::raster("cover", photocraft_color::PixelFormat::RGBA8);
        e.visible = false;
        e.clipped = !adjusted;
        top.visible = adjusted;
        let (member, cover) = (e.id, top.id);
        let layers = if adjusted { vec![e, invert(), top] } else { vec![e, top] };
        let (mut doc, red) = red_under(29, 37, layers);
        let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
        doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { linked: true, ..VectorMask::new(path) });
        let mut app = transform_red(doc, red);
        let props = "layer.setProps";
        let edits = if adjusted {
            vec![(props, json!({"layer":member.0,"clipped":true})), (props, json!({"layer":member.0,"clipped":false}))]
        } else {
            vec![
                (props, json!({"layer":cover.0,"visible":true})),
                ("layer.vectorMask.edit", json!({"layer":red.0,"linked":false})),
                (props, json!({"layer":member.0,"visible":true,"blend":"Multiply"})),
                (props, json!({"layer":member.0,"visible":false})),
            ]
        };
        for (command, edit) in edits {
            edit_red_command(&mut app, red, command, edit);
            let d = &app.session.active().unwrap().doc;
            let direct = photocraft_compose::flatten(d).to_rgba8();
            let fresh = transform_red((**d).clone(), red);
            for a in [&*app, &*fresh] {
                let pv = a.transform_preview.as_ref().unwrap();
                assert!(pv.above.as_ref().is_none_or(|a| a.frame().is_none()));
                assert!(photocraft_compose::flatten(&pv.doc).to_rgba8().pixels.as_chunks::<4>().0.iter().all(|p| p[3] == 0));
                let visible =
                    if d.layer(member).unwrap().clipped { styled_on_canvas(a) } else { moving_image(a).pixels.iter().map(|p| p.to_array()).collect() };
                assert_eq!(visible.len() * 4, direct.pixels.len());
                for ([r, g, b, a], p) in visible.into_iter().zip(direct.pixels.as_chunks::<4>().0) {
                    let value = Color32::from_rgba_premultiplied(r, g, b, a);
                    assert_eq!(value.to_srgba_unmultiplied(), *p);
                    assert_eq!(value, Color32::from_rgba_unmultiplied(p[0], p[1], p[2], p[3]));
                }
            }
        }
    }
}

#[derive(Default)]
struct Submitted(std::collections::HashMap<egui::TextureId, egui::ColorImage>);

impl Submitted {
    fn upload(&mut self, pass: &egui::FullOutput) {
        for (&id, changes) in &pass.textures_delta.set {
            if id == egui::TextureId::default() {
                continue;
            }
            for delta in changes {
                let egui::ImageData::Color(image) = &delta.image;
                if let Some([x, y]) = delta.pos {
                    let old = self.0.get_mut(&id).unwrap();
                    let w = old.size[0];
                    for (r, line) in image.pixels.chunks_exact(image.size[0]).enumerate() {
                        let at = (y + r) * w + x;
                        old.pixels[at..at + line.len()].copy_from_slice(line);
                    }
                } else {
                    self.0.insert(id, (**image).clone());
                }
            }
        }
    }

    fn read(&mut self, app: &mut PhotocraftApp, phase: &str) -> Vec<[u8; 4]> {
        self.read_grid(app, phase, 1)
    }

    fn read_grid(&mut self, app: &mut PhotocraftApp, phase: &str, step: usize) -> Vec<[u8; 4]> {
        self.picture(app, phase, step, false)
    }

    fn picture(&mut self, app: &mut PhotocraftApp, phase: &str, step: usize, overlay: bool) -> Vec<[u8; 4]> {
        self.modulated_picture(app, phase, step, overlay, 255)
    }

    fn modulated_picture(&mut self, app: &mut PhotocraftApp, phase: &str, step: usize, overlay: bool, tint: u8) -> Vec<[u8; 4]> {
        use craft::ui::canvas::{Canvas, canvas_space};
        use craft::ui::contract::ShowContainer;
        let ctx = app.ctx().clone();
        let doc = app.session.active().unwrap().doc.id;
        let pv = app.transform_preview.as_ref().unwrap();
        assert!(pv.ready());
        assert_eq!(pv.above.as_ref().is_some_and(|a| a.frame().is_some()), overlay);
        assert!(photocraft_compose::flatten(&pv.doc).to_rgba8().pixels.as_chunks::<4>().0.iter().all(|p| p[3] == 0));
        assert!(super::draw::preview_display(app, &ctx).is_none());
        let room = egui::Rect::from_min_size(egui::pos2(32., 48.), egui::vec2(129., 137.));
        let zoom = 1. / step as f64;
        let view = craft::behavior::CanvasView::new(room, Point::new(14.5, 18.5), zoom);
        for _ in 0..3 {
            let mut rect = egui::Rect::NOTHING;
            let mut picture = Vec::new();
            let mut pass = ctx.run_ui(
                egui::RawInput { screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(400., 300.))), ..Default::default() },
                |ui| {
                    Canvas::new("Transform").view(view).show_at(ui, room, |ui, body| {
                        let Some(space) = canvas_space(&body.env) else { return };
                        rect = egui::Rect::from_min_max(space.view.to_screen(Point::new(0., 0.)), space.view.to_screen(Point::new(29., 37.)));
                        assert!(ui.clip_rect().contains_rect(rect));
                        assert_eq!(rect.size(), egui::vec2(29., 37.) * zoom as f32);
                        let shown = show_in_canvas(app, ui, body.rect, 0., doc);
                        assert!(shown.shown);
                        picture = shown.picture;
                    });
                },
            );
            self.upload(&pass);
            let freed = pass.textures_delta.free.clone();
            pass.textures_delta.clear();
            let shapes = picture
                .into_iter()
                .map(|shape| egui::epaint::ClippedShape { shape, clip_rect: room, transform_after_tessellation: Default::default() })
                .collect();
            let draws = ctx.tessellate(shapes, pass.pixels_per_point);
            let pixels = if !draws.is_empty() {
                assert_eq!(draws.len(), 1 + usize::from(overlay), "{phase}");
                let mut merged = vec![[0; 4]; 29 * 37];
                for (index, draw) in draws.iter().enumerate() {
                    let egui::epaint::Primitive::Mesh(mesh) = &draw.primitive else { panic!("mesh missing") };
                    let img = &self.0[&mesh.texture_id];
                    let clip = draw.clip_rect.intersect(rect);
                    eprintln!("{phase}: texture={:?} size={:?} triangles={} clip={clip:?}", mesh.texture_id, img.size, mesh.indices.len() / 3);
                    let mut out = vec![[0; 4]; 29 * 37];
                    let mut hits = vec![false; out.len()];

                    assert!(mesh.vertices.iter().all(|v| v.color.to_array() == [tint; 4]));
                    for tri in mesh.indices.as_chunks::<3>().0 {
                        let [a, b, c] = tri.map(|i| mesh.vertices[i as usize]);
                        let cross = |u: egui::Vec2, v: egui::Vec2| u.x * v.y - u.y * v.x;
                        let det = cross(b.pos - a.pos, c.pos - a.pos);
                        if det == 0. {
                            continue;
                        }
                        for (i, px) in out.iter_mut().enumerate() {
                            if !(i % 29).is_multiple_of(step) || !(i / 29).is_multiple_of(step) {
                                continue;
                            }
                            let p = rect.min + egui::vec2((i % 29) as f32 + 0.5, (i / 29) as f32 + 0.5) * zoom as f32;
                            assert_eq!((p.x.fract(), p.y.fract()), (0.5, 0.5));
                            if !clip.contains(p) {
                                continue;
                            }
                            let s = cross(p - a.pos, c.pos - a.pos) / det;
                            let t = cross(b.pos - a.pos, p - a.pos) / det;
                            if s >= 0. && t >= 0. && s + t <= 1. {
                                let uv = a.uv + (b.uv - a.uv) * s + (c.uv - a.uv) * t;
                                let x = uv.x * img.size[0] as f32;
                                let y = uv.y * img.size[1] as f32;
                                if open(app).session.interpolation() != Interpolation::NearestNeighbor {
                                    assert!(((x.fract() - 0.5).abs() + (y.fract() - 0.5).abs()) * 255. < 0.5);
                                }

                                let c = img.pixels[y.floor() as usize * img.size[0] + x.floor() as usize].to_array();
                                let c = c.map(|v| ((u16::from(v) * u16::from(tint) + 127) / 255) as u8);
                                if hits[i] {
                                    assert_eq!(*px, c);
                                }
                                *px = c;
                                hits[i] = true;
                            }
                        }
                    }

                    if index == 0 {
                        merged = out;
                    } else {
                        // This fixture's covering image is binary alpha.
                        for (p, c) in merged.iter_mut().zip(out) {
                            if c[3] != 0 {
                                assert_eq!(c[3], 255);
                                *p = c;
                            }
                        }
                    }
                }
                Some(merged)
            } else {
                None
            };
            for id in freed {
                self.0.remove(&id);
            }
            if let Some(px) = pixels {
                return px;
            }
        }
        panic!("no submitted image")
    }
}
/// Compare every preview image of one warp case with its committed render, preserving the same
/// three difference counts, the sampled spots and the failure record.
fn warp_image_deltas(
    images: Vec<(&'static str, Vec<[u8; 4]>)>,
    direct: &[[u8; 4]],
    kind: &'static str,
    moved: bool,
    committed: bool,
    failures: &mut Vec<(&'static str, bool, &'static str, [usize; 3])>,
) {
    for (phase, pixels) in images {
        let mut delta = [0usize; 3];
        for (p, c) in pixels.iter().zip(direct) {
            delta[0] += usize::from(*p != *c);
            delta[1] += usize::from(p[3] != c[3]);
            delta[2] += usize::from(p[3] > 0 && c[3] > 0 && p[..3] != c[..3]);
        }
        let spots = |v: &[[u8; 4]]| [0, 8, 10, 11, 12, 25].map(|x| v[9 * 29 + x]);
        eprintln!("G_result {kind} {moved} {phase} committed={committed} delta={delta:?} live={:?} canvas={:?}", spots(&pixels), spots(direct));
        if delta != [0; 3] {
            failures.push((kind, moved, phase, delta));
        }
    }
}

/// The fixed context of one warp case's phase loop.
struct WarpPhase<'a> {
    ctx: &'a egui::Context,
    frame: &'a mut Submitted,
    kind: &'static str,
    moved: bool,
    tx: u64,
    rev: u64,
    red: photocraft_doc::LayerId,
    filter: Interpolation,
    quad: [[f64; 2]; 4],
    rect: (i32, i32, i32, i32),
}

/// Every phase of one warp case: box, warp, back, again, plus the interior-handle pull and its
/// restore. Keeps the same command order, assertions, mesh checks and preview reads.
fn warp_phase_images(app: &mut PhotocraftApp, c: WarpPhase<'_>) -> Vec<(&'static str, Vec<[u8; 4]>)> {
    let (ctx, frame, kind, moved, tx, rev, red, filter, quad) = (c.ctx, c.frame, c.kind, c.moved, c.tx, c.rev, c.red, c.filter, c.quad);
    let (x, y, w, h) = c.rect;
    let mut images = Vec::new();
    for phase in ["box", "warp", "back", "again"] {
        match phase {
            "warp" | "again" => {
                crate::menus::invoke(app, ctx, "edit.transform.warp", json!({})).unwrap();
            }
            "back" => {
                app.run("edit.undo", json!({})).unwrap();
            }
            _ => {}
        }
        end_if_left(app);
        follow_edits(app);
        let t = open(app);
        assert_eq!(t.id, tx);
        assert_eq!(app.session.active().unwrap().selected_layers(), &[red]);
        assert_eq!(app.session.active().unwrap().revision, rev);
        assert_eq!(t.session.interpolation(), filter);
        let warp = t.session.warp();
        assert_eq!(warp.is_some(), matches!(phase, "warp" | "again"));
        if let Some(warp) = warp {
            for (corner, [u, v]) in quad.iter().zip([[0., 0.], [29., 0.], [29., 37.], [0., 37.]]) {
                let (x, y) = warp.warp.map(u, v);
                assert!((x - corner[0]).abs() < 1e-8 && (y - corner[1]).abs() < 1e-8);
            }
        } else {
            assert_eq!(quad_of(t), quad);
        }
        eprintln!(
            "G {kind} {moved} {phase} tx={tx} rev={rev} filter={filter:?} masks={:?} quad={:?} mapped={:?}",
            (x, y, w, h),
            quad_of(t),
            warp.map(|w| [w.warp.map(0., 0.), w.warp.map(29., 37.)])
        );
        images.push((phase, frame.read(app, phase)));
        if moved && kind == "column" && phase == "again" {
            // Moving only an interior handle must restore mesh
            // sampling, even with the same four outer corners.
            let before = warp_mesh(app);
            let mut pulled = before.clone();
            pulled.points[5] += Vec2::new(3., 2.);
            pull_mesh(app, 2, pulled);
            let changed = warp_mesh(app);
            for i in [0, 3, 12, 15] {
                assert_eq!(before.points[i], changed.points[i]);
            }
            assert_ne!(changed.points[5], before.points[5]);
            let _ = frame.read(app, "pulled");
            assert!(app.transform_preview.as_ref().unwrap().clip.as_ref().unwrap().mesh_texture().is_some());
            app.run("edit.undo", json!({})).unwrap();
            end_if_left(app);
            follow_edits(app);
            assert_eq!(warp_mesh(app).points, before.points);
            images.push(("restored", frame.read(app, "restored")));
            assert!(app.transform_preview.as_ref().unwrap().clip.as_ref().unwrap().mesh_texture().is_none());
        }
    }
    images
}

#[test]
fn untouched_warp_respects_document_sampling_after_a_box_edit() {
    let mut failures = Vec::new();
    for kind in ["point", "column", "left"] {
        for moved in [false, true] {
            let mut e = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
            e.clipped = true;
            let member = e.id;
            let (doc, red) = red_under(29, 37, vec![e]);
            let mut app = select_red(doc, member);
            let ctx = app.ctx().clone();
            PhotocraftApp::setup_context(&ctx, Default::default());
            let (x, y, w, h) = match kind {
                "point" => (25, 9, 1, 1),
                "left" => (0, 0, 12, 37),
                _ => (11, 0, 1, 37),
            };
            app.run("select.rect", json!({"x":x,"y":y,"width":w,"height":h})).unwrap();
            app.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
            let id = app.session.active().unwrap().doc.layers[2].id;
            if kind == "point" {
                app.run("layer.setProps", json!({"layer":id.0,"blend":"Dissolve","opacity":0.5})).unwrap();
            }
            app.run("layer.select", json!({"layer":red.0})).unwrap();
            let before = app.session.active().unwrap().doc.clone();
            assert!(before.selection.is_none());
            assert_eq!(before.layers.iter().map(|l| l.id).collect::<Vec<_>>(), vec![red, member, id]);
            let i = before.layer(id).unwrap();
            assert!(i.visible && !i.clipped && matches!(i.content, LayerContent::Adjustment(photocraft_doc::Adjustment::Invert)));
            assert_eq!(
                (i.blend, i.opacity),
                if kind == "point" { (photocraft_color::BlendMode::Dissolve, 0.5) } else { (photocraft_color::BlendMode::Normal, 1.) }
            );
            let mask = i.mask.as_ref().unwrap();
            assert!(mask.enabled);
            for row in 0..37 {
                for col in 0..29 {
                    assert_eq!(mask.value(col, row), if (x..x + w).contains(&col) && (y..y + h).contains(&row) { 1. } else { 0. });
                }
            }
            crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
            let tx = open(&app).id;
            let rev = app.session.active().unwrap().revision;
            let filter = if kind == "point" { Interpolation::Bilinear } else { Interpolation::NearestNeighbor };
            let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(filter), 0.);
            let start = *open(&app).session.state();
            let to = if kind == "point" { start.moved(Vec2::new(17., 0.)) } else { start.scaled_about_pivot(3., 3.) };
            if moved {
                box_events(&mut app, 1, &[to]);
            }
            settle(&mut app);
            let quad = quad_of(open(&app));
            let mut frame = Submitted::default();
            let images = warp_phase_images(&mut app, WarpPhase { ctx: &ctx, frame: &mut frame, kind, moved, tx, rev, red, filter, quad, rect: (x, y, w, h) });
            commit(&mut app);
            assert!(app.ui.transform.is_none());
            let st = app.session.active().unwrap();
            let rendered = photocraft_compose::flatten(&st.doc).to_rgba8();
            let direct = rendered.pixels.as_chunks::<4>().0;
            let committed = st.revision != rev;
            assert!(committed || !moved);
            warp_image_deltas(images, direct, kind, moved, committed, &mut failures);
            if committed {
                app.run("edit.undo", json!({})).unwrap();
            }
            let st = app.session.active().unwrap();
            assert!(st.doc.layers == before.layers && st.doc.selection == before.selection);
            assert_eq!(st.selected_layers(), &[red]);
            assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == photocraft_compose::flatten(&before).to_rgba8().pixels);
        }
    }
    assert!(failures.is_empty(), "{failures:?}");
}

#[test]
fn a_faint_vector_exterior_can_still_reveal_painted_mask_tiles() {
    use photocraft_doc::Layer;
    for (f, density) in [(-1_000_000, 100), (-200_000, 100), (-1_000_000, 60)] {
        let mut e = Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        let member = e.id;
        e.clipped = true;
        let (doc, red) = red_under(16, 16, vec![e]);
        let mut app = select_red(doc, member);
        app.run("select.rect", json!({"x":4,"y":4,"width":8,"height":8})).unwrap();
        app.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
        let id = app.session.active().unwrap().doc.layers[2].id;
        // The shallow edge leaves positive coverage below half a U16 step
        // at the exterior probe, far outside this small canvas.
        let knots = [[f, f], [f + 131072, f + 1], [f + 131072, f + 2], [f, f + 2]];
        app.run("layer.vectorMask.add", json!({"layer":id.0,"path":{"inverted":true,"subpaths":[{"closed":true,"knots":knots}]}})).unwrap();
        if density != 100 {
            app.run("layer.vectorMask.edit", json!({"layer":id.0,"density":density})).unwrap();
        }
        app.run("layer.select", json!({"layer":red.0})).unwrap();
        let ctx = app.ctx().clone();
        crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
        for step in ["start", "half", "restore"] {
            if step != "start" {
                edit_above_red(&mut app, red, json!({"layer":id.0,"opacity":if step=="half"{0.5}else{1.}}));
            }
            let d = &app.session.active().unwrap().doc;
            let adj = d.layer(id).unwrap();
            let v = adj.vector_mask.as_ref().unwrap();
            let m = adj.mask.as_ref().unwrap();
            assert!(v.enabled && v.path.inverted && m.enabled && m.density == 1. && v.feather == 0.);
            assert!((v.density - density as f32 / 100.).abs() < f32::EPSILON);
            let sub = &v.path.subpaths[0];
            assert!(sub.closed && sub.knots.len() == 4);
            for (point, [x, y]) in sub.knots.iter().zip(knots) {
                assert_eq!([point.anchor.x, point.anchor.y], [x as f64, y as f64]);
            }
            for y in 0..16 {
                for x in 0..16 {
                    assert_eq!(m.value(x, y), if (4..12).contains(&x) && (4..12).contains(&y) { 1. } else { 0. });
                }
            }
            let direct = photocraft_compose::flatten(d).to_rgba8();
            let expected = direct.pixels.as_chunks::<4>().0;
            assert_ne!(expected[0], expected[8 * 16 + 8]);
            for a in [&*app, &*transform_red((**d).clone(), red)] {
                assert!(styled_on_canvas(a) == expected, "origin={f} density={density} {step}");
            }
        }
    }
}

fn fractional_window(threshold: bool) -> (Box<PhotocraftApp>, LayerId, LayerId) {
    use photocraft_doc::Adjustment;
    let g = inversion_window(1.);
    let group = g.id;
    let (doc, red) = red_under(29, 37, vec![g]);
    let mut app = select_red(doc, group);
    if threshold {
        app.run("layer.newAdjustmentLayer.threshold", json!({"level":77})).unwrap();
        let th = app.session.active().unwrap().active_layer.unwrap();
        app.run("layer.moveTo", json!({"layer":th.0,"target":group.0,"position":"above"})).unwrap();
    }
    app.run("layer.setProps", json!({"layer":group.0,"opacity":0.26})).unwrap();
    app.run("layer.select", json!({"layer":red.0})).unwrap();
    let doc = &app.session.active().unwrap().doc;
    assert_eq!(doc.layers[0].id, red);
    assert_eq!(doc.layers[1].id, group);
    assert_eq!(doc.layers[1].opacity, 0.26);
    assert!(doc.selection.is_none());
    assert_eq!(doc.layers.len(), if threshold { 3 } else { 2 });
    if threshold {
        assert!(
            doc.layers[2].visible
                && !doc.layers[2].clipped
                && matches!(doc.layers[2].content,LayerContent::Adjustment(Adjustment::Threshold{level}) if level ==77./255.)
        );
    }
    (app, red, group)
}

#[test]
fn a_soft_group_opened_at_fractional_strength_tracks_further_edits() {
    for threshold in [true, false] {
        let (mut app, red, group) = fractional_window(threshold);
        let ctx = app.ctx().clone();
        PhotocraftApp::setup_context(&ctx, Default::default());
        crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
        let mut frame = Submitted::default();
        let rev = app.session.active().unwrap().revision;
        for changed in [false, true] {
            if changed {
                edit_above_red(&mut app, red, json!({"layer":group.0,"opacity":0.30}));
            }
            let st = app.session.active().unwrap();
            assert_eq!(st.revision != rev, changed);
            assert_eq!(st.doc.layers[1].opacity, if changed { 0.30 } else { 0.26 });
            let expected = photocraft_compose::flatten(&st.doc).to_rgba8();
            let fresh = transform_red((*st.doc).clone(), red);
            assert!(moving_image(&fresh).pixels == moving_image(&app).pixels);
            assert!(frame.read(&mut app, "strength") == expected.pixels.as_chunks::<4>().0);
        }
        let held = moving_image(&app);
        edit_above_red(&mut app, red, json!({"layer":group.0,"name":"renamed"}));
        assert!(Arc::ptr_eq(&held, &moving_image(&app)));
        let prior = app.session.active().unwrap().revision;
        commit(&mut app);
        assert_eq!(app.session.active().unwrap().revision, prior);
    }
}

#[test]
fn translated_soft_adjustments_use_the_document_grid_and_restore_the_held_image() {
    for threshold in [true, false] {
        let (mut app, red, _) = fractional_window(threshold);
        app.ui.tool = Tool::Move;
        app.ui.extras.rulers = false;
        let ctx = app.ctx().clone();
        PhotocraftApp::setup_context(&ctx, Default::default());
        let mut frame = Submitted::default();
        let app = &mut *app;
        // Collect the whole stream, including the uploads during the real key event.
        let tick = |app: &mut PhotocraftApp, frame: &mut Submitted, press: Option<bool>| {
            let mut input = egui::RawInput { screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1000., 700.))), ..Default::default() };
            if let Some(pressed) = press {
                input.events.push(egui::Event::Key { key: egui::Key::ArrowLeft, physical_key: None, pressed, repeat: false, modifiers: egui::Modifiers::NONE });
            }
            let mut pass = ctx.run_ui(input, |ui| {
                egui::CentralPanel::default().show(ui, |ui| crate::canvas::testing::document_area(app, ui));
            });
            frame.upload(&pass);
            for id in &pass.textures_delta.free {
                frame.0.remove(id);
            }
            pass.textures_delta.clear();
        };
        for _ in 0..4 {
            tick(app, &mut frame, None);
        }
        let view = &mut app.ui.views[0];
        view.zoom = 1.;
        view.center = [14.5, 18.5];
        view.clear_pending();
        tick(app, &mut frame, None);
        crate::menus::invoke(app, &ctx, "edit.freeTransform", json!({})).unwrap();
        let tx = open(app).id;
        let rev = app.session.active().unwrap().revision;
        let pre = app.session.active().unwrap().doc.clone();
        let original = photocraft_compose::flatten(&pre).to_rgba8();
        let initial = *open(app).session.state();
        let original_frame = frame.read(app, "start");
        assert!(original_frame == original.pixels.as_chunks::<4>().0);
        for press in [None, None, Some(true), Some(false)] {
            tick(app, &mut frame, press);
        }
        end_if_left(app);
        follow_edits(app);
        let shift = initial.moved(Vec2::new(-1., 0.));
        assert_eq!(open(app).session.quad(), shift.quad);
        let shifted = frame.read(app, "left");
        let base = moving_image(app);
        box_events(app, 21, &[initial.moved(Vec2::new(-2., 0.))]);
        let _ = frame.read(app, "further");
        assert!(Arc::ptr_eq(&base, &moving_image(app)));
        box_events(app, 22, &[initial]);
        assert!(frame.read(app, "return") == original_frame);
        let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::NearestNeighbor), 0.);
        box_events(app, 23, &[initial.moved(Vec2::new(-0.375, 0.))]);
        let _ = frame.read(app, "fractional");
        assert!(app.transform_preview.as_ref().unwrap().styled.is_none());
        assert!(moving_image(app).pixels.iter().map(|p| p.to_array()).eq(original_frame.iter().copied()));
        box_events(app, 24, &[shift]);
        let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
        assert!(frame.read(app, "restored") == shifted);
        let st = app.session.active().unwrap();
        assert_eq!(open(app).id, tx);
        assert_eq!(st.selected_layers(), &[red]);
        assert!(st.doc.selection.is_none() && st.doc.layers == pre.layers);
        assert_eq!(st.revision, rev);
        assert_eq!(open(app).session.quad(), shift.quad);
        commit(app);
        let st = app.session.active().unwrap();
        assert_ne!(st.revision, rev);
        let result = photocraft_compose::flatten(&st.doc).to_rgba8();
        let direct = result.pixels.as_chunks::<4>().0;
        assert_eq!(shifted.len(), direct.len());
        for (i, (p, c)) in shifted.iter().zip(direct).enumerate() {
            assert_eq!(p, c, "threshold={threshold} x={} y={}", i % 29, i / 29);
        }
        app.run("edit.undo", json!({})).unwrap();
        let st = app.session.active().unwrap();
        assert!(st.doc.layers == pre.layers && st.doc.selection == pre.selection);
        assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == original.pixels);
        assert_eq!(st.selected_layers(), &[red]);
    }
}

/// The fixed labels of one clipping-base step.
struct ClippingStep<'a> {
    step: &'a str,
    before: u64,
    tx: u64,
    expected: [[f64; 2]; 4],
    red: photocraft_doc::LayerId,
    member: photocraft_doc::LayerId,
    adjustment: photocraft_doc::LayerId,
    soft: bool,
    conditioned: bool,
    multi: bool,
}

/// The full state of one clipping-base step, preserving every original assertion.
fn check_clipping_step(app: &PhotocraftApp, d: &photocraft_doc::Document, c: ClippingStep<'_>) {
    let ClippingStep { step, before, tx, expected, red, member, adjustment, soft, conditioned, multi } = c;
    let st = app.session.active().unwrap();
    assert_eq!(st.revision != before, step != "start");
    assert_eq!(st.selected_layers(), &[red]);
    assert_eq!((open(app).id, quad_of(open(app))), (tx, expected));
    let b = d.layer(red).unwrap();
    let e = d.layer(member).unwrap();
    assert_eq!(e.clipped, step != "start");
    assert_eq!(e.visible, (soft && !conditioned) || (multi && step != "start"));
    if soft {
        assert_eq!(d.layer(adjustment).unwrap().opacity, 0.26);
    }
    assert_eq!(e.blend, if multi && step != "start" { photocraft_color::BlendMode::Multiply } else { photocraft_color::BlendMode::Normal });
    if !soft || conditioned {
        assert_eq!(b.vector_mask.as_ref().unwrap().linked, !matches!(step, "unlink" | "range"));
    }
    assert_eq!(!b.blend_if.is_default(), conditioned || step == "range");
}

#[test]
fn clipping_base_coverage_and_external_adjustments_have_distinct_owners() {
    use photocraft_color::PixelFormat;
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};

    for case in ["member", "range", "fixed", "hidden", "ink", "soft-member", "soft-point", "soft-unlink"] {
        let mut e = Layer::raster("member", PixelFormat::RGBA8);
        let mut top = Layer::raster("cover", PixelFormat::RGBA8);
        let soft = case.starts_with("soft-");
        let conditioned = case == "soft-unlink";
        let member_ink = case == "soft-point";
        let multi = matches!(case, "member" | "soft-member");
        e.visible = soft && !conditioned;
        if member_ink {
            e.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(27, 35, 28, 36), &[0., 1., 0., 1.]);
        }
        top.visible = case != "hidden";
        let mut i = if soft { inversion_window(1.) } else { invert() };
        let adjustment = i.id;
        let masked = matches!(case, "fixed" | "hidden");
        let rect = |r| VectorMask::new(Path::new(vec![Subpath::polygon(&[(0., 0.), (r, 0.), (r, 37.), (0., 37.)])]));
        if masked {
            i.vector_mask = Some(rect(12.));
        }
        if case == "ink" {
            top.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(8, 9, 9, 10), &[0., 1., 0., 1.]);
        }
        let member = e.id;
        let (mut doc, red) = red_under(29, 37, if case == "soft-member" { vec![e, i] } else { vec![e, i, top] });
        if !soft || conditioned {
            doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { linked: true, ..rect(14.5) });
        }
        let mut app = select_red(doc, red);
        if soft {
            app.run("layer.setProps", json!({"layer":adjustment.0,"opacity":0.26})).unwrap();
        }
        if conditioned {
            app.run("layer.layerStyle.blendingOptions", json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":[128,255]}})).unwrap();
        }
        let ctx = app.ctx().clone();
        crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
        let tx = open(&app).id;
        let expected = quad_of(open(&app));
        let visible = |app: &PhotocraftApp, step: &str| {
            let pv = app.transform_preview.as_ref().unwrap();
            assert!(photocraft_compose::flatten(&pv.doc).to_rgba8().pixels.as_chunks::<4>().0.iter().all(|p| p[3] == 0));
            let mut visible: Vec<_> = if step == "start" { moving_image(app).pixels.iter().map(|p| p.to_array()).collect() } else { styled_on_canvas(app) };
            if let Some((img, r)) = pv.above.as_ref().and_then(|a| a.shown.as_ref()) {
                assert!(case == "ink" || (member_ink && step == "start"));
                assert_eq!(img.size, [r.width() as usize, r.height() as usize]);
                for y in r.y0..r.y1 {
                    for x in r.x0..r.x1 {
                        let p = img.pixels[(y - r.y0) as usize * img.size[0] + (x - r.x0) as usize];
                        if p.a() > 0 {
                            assert_eq!((x, y), if member_ink { (27, 35) } else { (8, 9) });
                            assert_eq!(p.to_array(), [0, 255, 0, 255]);
                            visible[y as usize * 29 + x as usize] = p.to_array();
                        }
                    }
                }
            } else {
                assert_ne!(case, "ink");
            }
            visible
        };
        let initial = visible(&app, "start");
        let compare = |step: &str, actual: &[[u8; 4]], direct: &[[u8; 4]]| {
            assert_eq!(actual.len(), direct.len());
            for (i, (&p, &d)) in actual.iter().zip(direct).enumerate() {
                let p = Color32::from_rgba_premultiplied(p[0], p[1], p[2], p[3]);
                if conditioned {
                    // The half-covered column can lose a code on conversion
                    // back to straight colour. Its stored bytes must not change.
                    assert_eq!(p.to_array(), initial[i], "{case} {step} {i}");
                    assert_eq!(p.to_srgba_unmultiplied(), Color32::from_rgba_unmultiplied(d[0], d[1], d[2], d[3]).to_srgba_unmultiplied());
                } else {
                    assert_eq!(p.to_srgba_unmultiplied(), d, "{case} {step} {i}");
                }
                assert_eq!(p, Color32::from_rgba_unmultiplied(d[0], d[1], d[2], d[3]));
            }
        };
        let mut steps = vec!["start", "clip"];
        if case == "range" {
            steps.extend(["unlink", "range"]);
        }
        if conditioned {
            steps.push("unlink");
        }
        for step in steps {
            let before = app.session.active().unwrap().revision;

            match step {
                "clip" => {
                    edit_above_red(
                        &mut app,
                        red,
                        if case == "soft-member" {
                            json!({"layer":member.0,"clipped":true,"blend":"Multiply"})
                        } else if multi {
                            json!({"layer":member.0,"clipped":true,"visible":true,"blend":"Multiply"})
                        } else {
                            json!({"layer":member.0,"clipped":true})
                        },
                    );
                }
                "unlink" => edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":red.0,"linked":false})),
                "range" => edit_red_command(
                    &mut app,
                    red,
                    "layer.layerStyle.blendingOptions",
                    json!({"layer":red.0,"blendIf":{"channel":"red","thisLayer":[128,255]}}),
                ),
                _ => {}
            }
            let st = app.session.active().unwrap();
            let d = &st.doc;
            check_clipping_step(&app, d, ClippingStep { step, before, tx, expected, red, member, adjustment, soft, conditioned, multi });
            let direct = photocraft_compose::flatten(d).to_rgba8();
            let fresh = transform_red((**d).clone(), red);
            for a in [&app, &fresh] {
                compare(step, &visible(a, step), direct.pixels.as_chunks::<4>().0);
            }
        }
        if masked {
            let before = app.session.active().unwrap().doc.clone();
            let mut cold = transform_red((*before).clone(), red);
            for a in [&mut app, &mut cold] {
                let id = open(a).id;
                let rev = a.session.active().unwrap().revision;
                let _ = a.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
                move_box(a, 17., 0.);
                end_if_left(a);
                follow_edits(a);
                assert_eq!(open(a).id, id);
                assert_eq!(open(a).session.interpolation(), Interpolation::Bilinear);
                assert_eq!(quad_of(open(a)), expected.map(|[x, y]| [x + 17., y]));
                assert_eq!(a.session.active().unwrap().revision, rev);
                assert_eq!(a.session.active().unwrap().selected_layers(), &[red]);
                let shown = visible(a, "move");
                commit(a);
                assert!(a.ui.transform.is_none());
                let direct = photocraft_compose::flatten(&a.session.active().unwrap().doc).to_rgba8();
                compare("moved", &shown, direct.pixels.as_chunks::<4>().0);
                a.run("edit.undo", json!({})).unwrap();
                let st = a.session.active().unwrap();
                assert!(st.doc.layers == before.layers && st.doc.selection == before.selection);
                assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == photocraft_compose::flatten(&before).to_rgba8().pixels);
                assert_eq!(st.selected_layers(), &[red]);
            }
        }
    }
}

#[test]
fn a_reduced_warp_filters_the_final_document_colours_after_translation() {
    for (x, y) in [(23, 17), (25, 9)] {
        let mut e = photocraft_doc::Layer::raster("empty", photocraft_color::PixelFormat::RGBA8);
        e.clipped = true;
        let member = e.id;
        let (doc, red) = red_under(29, 37, vec![e]);
        let mut app = select_red(doc, member);
        let ctx = app.ctx().clone();
        PhotocraftApp::setup_context(&ctx, Default::default());
        app.run("select.rect", json!({"x":x,"y":y,"width":1,"height":1})).unwrap();
        app.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
        let id = app.session.active().unwrap().doc.layers[2].id;
        app.run("layer.setProps", json!({"layer":id.0,"blend":"Dissolve","opacity":0.5})).unwrap();
        app.run("layer.select", json!({"layer":red.0})).unwrap();
        let before = app.session.active().unwrap().doc.clone();
        crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
        let tx = open(&app).id;
        let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
        let shifted = open(&app).session.state().moved(Vec2::new(17., 0.));
        box_events(&mut app, 1, &[shifted]);
        settle(&mut app);
        let quad = quad_of(open(&app));
        let mut frames = Submitted::default();
        let mut reduced = Vec::new();
        for phase in ["warp", "back", "again"] {
            if phase == "back" {
                app.run("edit.undo", json!({})).unwrap();
            } else {
                crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
            }
            end_if_left(&mut app);
            follow_edits(&mut app);
            assert_eq!(open(&app).id, tx);
            assert_eq!(open(&app).session.warp().is_none(), phase == "back");
            if phase == "back" {
                assert_eq!(quad_of(open(&app)), quad);
                let _ = frames.read(&mut app, phase);
                continue;
            }
            let full = frames.read(&mut app, phase);
            reduced.push(frames.read_grid(&mut app, phase, 2));
            assert!(full == frames.read(&mut app, phase));
        }
        commit(&mut app);
        let direct = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
        let expected = direct.pixels.as_chunks::<4>().0;
        for screen in reduced {
            for y in (0..37).step_by(2) {
                for x in (0..29).step_by(2) {
                    assert_eq!(screen[y * 29 + x], expected[y * 29 + x], "({x},{y})");
                }
            }
        }
        app.run("edit.undo", json!({})).unwrap();
        let st = app.session.active().unwrap();
        assert!(st.doc.layers == before.layers && st.doc.selection == before.selection);
        assert_eq!(st.selected_layers(), &[red]);
    }
}

/// The labels of one linked-mask screen's diagnostics.
struct LinkedMaskScreen<'a> {
    threshold: bool,
    step: &'a str,
    kind: &'a str,
    tx: u64,
    dx: f64,
    mask_enabled: bool,
}

/// One linked-mask screen against the committed render: the same four difference counts, the
/// sampled spots, diagnostics and the mask-enabled/threshold assertions.
fn check_linked_mask_screen(app: &PhotocraftApp, c: LinkedMaskScreen<'_>, screen: &[[u8; 4]], expected: &[[u8; 4]]) {
    let (threshold, step, kind, tx, dx, mask_enabled) = (c.threshold, c.step, c.kind, c.tx, c.dx, c.mask_enabled);
    assert_eq!(screen.len(), expected.len());
    let mut diff = [0; 4];
    let mut straight = Vec::new();
    for (a, b) in screen.iter().zip(expected) {
        let color = Color32::from_rgba_premultiplied(a[0], a[1], a[2], a[3]);
        let dst = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]);
        let bytes = color.to_srgba_unmultiplied();
        straight.push(bytes);
        diff[0] += usize::from(color != dst);
        diff[1] += usize::from(bytes != *b);
        diff[2] += usize::from(a[3] != b[3]);
        diff[3] += usize::from(a[3] > 0 && b[3] > 0 && bytes[..3] != b[..3]);
    }
    let spots = |p: &[[u8; 4]]| [8, 14, 25].map(|x| p[9 * 29 + x]);
    eprintln!(
        "N {threshold} {step} {kind} tx={tx} revision={} dx={dx} diff={diff:?} premul={:?} straight={:?} doc={:?}",
        app.session.active().unwrap().revision,
        spots(screen),
        spots(&straight),
        spots(expected)
    );
    assert_eq!(diff[2], 0);
    // With the mask enabled during motion the old sampler
    // carries the adjusted colour, even on a fresh open.
    if step != "enable" || threshold {
        assert_eq!(diff[0], 0);
    }
    if !mask_enabled || threshold {
        assert_eq!(diff[1], 0);
    }
}

/// One egui tick with an optional key press, uploading its textures and freeing the retired
/// ones: the same input, run_ui, upload and clear sequence the inline closures used.
fn tick_canvas(ctx: &egui::Context, app: &mut PhotocraftApp, frame: &mut Submitted, press: Option<(egui::Key, bool)>) {
    let mut input = egui::RawInput { screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1000., 700.))), ..Default::default() };
    if let Some((key, pressed)) = press {
        input.events.push(egui::Event::Key { key, physical_key: None, pressed, repeat: false, modifiers: egui::Modifiers::NONE });
    }
    let mut pass = ctx.run_ui(input, |ui| {
        egui::CentralPanel::default().show(ui, |ui| crate::canvas::testing::document_area(app, ui));
    });
    frame.upload(&pass);
    for id in &pass.textures_delta.free {
        frame.0.remove(id);
    }
    pass.textures_delta.clear();
}

#[test]
fn linked_mask_edits_survive_entering_and_leaving_an_integer_translation() {
    use photocraft_doc::{Path, Subpath, VectorMask};

    for threshold in [false, true] {
        let (source, red, group) = fractional_window(threshold);
        let mut doc = (*source.session.active().unwrap().doc).clone();
        let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
        doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { linked: true, enabled: false, ..VectorMask::new(path) });
        let mut app = select_red(doc, red);
        app.ui.tool = Tool::Move;
        app.ui.extras.rulers = false;
        let ctx = app.ctx().clone();
        PhotocraftApp::setup_context(&ctx, Default::default());
        let mut frame = Submitted::default();
        let app = &mut *app;
        for _ in 0..4 {
            tick_canvas(&ctx, app, &mut frame, None);
        }
        let view = &mut app.ui.views[0];
        view.zoom = 1.;
        view.center = [14.5, 18.5];
        view.clear_pending();
        tick_canvas(&ctx, app, &mut frame, None);
        crate::menus::invoke(app, &ctx, "edit.freeTransform", json!({})).unwrap();

        let tx = open(app).id;
        for step in ["start", "left", "enable", "return", "disable"] {
            eprintln!("Nstep {threshold} {step}");
            let prior = app.session.active().unwrap().revision;
            if matches!(step, "left" | "return") {
                let key = if step == "left" { egui::Key::ArrowLeft } else { egui::Key::ArrowRight };
                for press in [None, None, Some((key, true)), Some((key, false))] {
                    tick_canvas(&ctx, app, &mut frame, press);
                }
            } else if matches!(step, "enable" | "disable") {
                edit_red_command(app, red, "layer.vectorMask.edit", json!({"layer":red.0,"enabled":step=="enable"}));
            }
            end_if_left(app);
            follow_edits(app);
            let st = app.session.active().unwrap();
            let d = st.doc.clone();
            let shifted = matches!(step, "left" | "enable");
            let dx = if shifted { -1. } else { 0. };
            let mask = d.layer(red).unwrap().vector_mask.as_ref().unwrap();
            assert!(mask.linked && mask.density == 1. && mask.feather == 0.);
            assert_eq!(mask.enabled, matches!(step, "enable" | "return"));
            assert_eq!(st.revision != prior, matches!(step, "enable" | "disable"));
            assert!(d.selection.is_none() && open(app).target.is_none() && !open(app).selection);
            assert_eq!(d.layer(group).unwrap().opacity, 0.26);
            assert_eq!(st.selected_layers(), &[red]);
            assert_eq!(open(app).layer, red.0);
            assert_eq!(open(app).id, tx);
            assert_eq!(quad_of(open(app)), corners([dx, 0., 29. + dx, 37.]));
            let mut cold = select_red((*d).clone(), red);
            let c = cold.ctx().clone();
            PhotocraftApp::setup_context(&c, Default::default());
            crate::menus::invoke(&mut cold, &c, "edit.freeTransform", json!({})).unwrap();
            if shifted {
                move_box(&mut cold, dx, 0.);
            }
            let image = frame.read(app, step);
            let fresh = Submitted::default().read(&mut cold, step);
            assert!(image == fresh, "{threshold} {step}");
            if shifted {
                commit(&mut cold);
                assert!(cold.ui.transform.is_none());
            }
            let direct = photocraft_compose::flatten(&cold.session.active().unwrap().doc).to_rgba8();
            let expected = direct.pixels.as_chunks::<4>().0;
            for (kind, screen) in [("live", &image), ("cold", &fresh)] {
                check_linked_mask_screen(app, LinkedMaskScreen { threshold, step, kind, tx, dx, mask_enabled: mask.enabled }, screen, expected);
            }
        }
    }
}

#[test]
fn unchanged_soft_coverage_is_shared_across_adjustment_projections() {
    let (app, red, id) = fractional_window(false);
    let mut doc = (*app.session.active().unwrap().doc).clone();
    let projected = |doc: &Document| {
        let (layers, native) = super::preview::after_clip(doc, red);
        assert!(native[0]);
        layers[0].mask.as_ref().unwrap().surface.tiles().next().unwrap().1.clone()
    };
    let coverage = photocraft_compose::masks::combined_mask(doc.layer(id).unwrap(), doc.bounds()).unwrap();
    let tile = coverage.tiles().next().unwrap().1;
    assert!(Arc::ptr_eq(tile, &projected(&doc)));
    doc.layer_mut(id).unwrap().opacity = 0.3;
    assert!(Arc::ptr_eq(tile, &projected(&doc)));
    doc.layer_mut(id).unwrap().vector_mask.as_mut().unwrap().density = 0.5;
    assert!(!Arc::ptr_eq(tile, &projected(&doc)));
    doc.layer_mut(id).unwrap().vector_mask.as_mut().unwrap().density = 1.;
    assert!(Arc::ptr_eq(tile, &projected(&doc)));
    doc.layers.push(inversion_window(1.));
    let last = doc.layers.last_mut().unwrap();
    last.opacity = 0.3;
    assert_ne!(last.id, id);
    let (layers, _) = super::preview::after_clip(&doc, red);
    assert!(!Arc::ptr_eq(tile, layers[1].mask.as_ref().unwrap().surface.tiles().next().unwrap().1));
}

#[test]
fn native_moves_reuse_the_baked_texture_across_edits_and_scale_changes() {
    use photocraft_geom::Rect;
    let (source, red, g) = fractional_window(false);
    let mut doc = (*source.session.active().unwrap().doc).clone();
    let s = doc.layer_mut(red).unwrap().surface_mut().unwrap();
    // Partial alpha exercises both conversions through a premultiplied texel.
    for y in 0..37 {
        for x in 0..29 {
            let rgba = [
                if (x + y) % 2 == 0 { 1.0 } else { 0. },
                ((x * 2 + y) % 61) as f32 / 63.,
                ((x + 3 * y) % 71) as f32 / 73.,
                ((x * 65 + 13 * y) % 253 + 1) as f32 / 255.,
            ];
            s.fill_rect(Rect::new(x, y, x + 1, y + 1), &rgba);
        }
    }
    let mut app = select_red(doc, red);
    let ctx = app.ctx().clone();
    PhotocraftApp::setup_context(&ctx, Default::default());
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    let initial = *open(&app).session.state();
    let mut current = moving_image(&app);
    for (step, (dx, dy, zoom)) in [
        (1., 0., 1.),
        (2., 0., 1.),
        (2., 0., 0.5),
        (2., 0., 1.),
        (0., 0., 1.),
        (1., -1., 1.),
        (0.25, 0., 1.),
        (-1., 2., 1.),
        (-1., 2., 1.),
        (-1., 2., 1.),
        (0., 0., 1.),
    ]
    .into_iter()
    .enumerate()
    {
        if step == 8 {
            edit_above_red(&mut app, red, json!({"layer":g.0,"opacity":0.30}));
        }
        if step == 9 {
            edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":g.0,"density":40}));
        }
        if !matches!(step, 2 | 3 | 8 | 9) {
            box_events(&mut app, step as u64 + 1, &[initial.moved(Vec2::new(dx, dy))]);
            settle(&mut app);
        }
        end_if_left(&mut app);
        follow_edits(&mut app);
        super::clip::prepare_translation(&mut app, zoom);
        let image = moving_image(&app);
        if !matches!(step, 2 | 3 | 8 | 9) {
            assert!(Arc::ptr_eq(&current, &image), "step {step}");
        }
        current = image;
        let doc = app.session.active().unwrap().doc.clone();
        let mut fresh = transform_red((*doc).clone(), red);
        if dx == 0. || dx == 0.25 {
            assert!(moving_image(&fresh).pixels == current.pixels);
            continue;
        }
        let (shown, plan) = super::draw::styled_composite(&app, zoom).unwrap();
        // Reference the ordinary framework sampler on the bare texture.
        move_box(&mut fresh, dx, dy);
        super::clip::prepare_translation(&mut fresh, 0.5);
        let (expected, reference) = super::draw::styled_composite(&fresh, zoom).unwrap();
        assert_eq!(plan.scale, reference.scale);
        assert!(shown == expected, "step {step}");
    }
}

#[test]
fn an_empty_non_normal_member_preserves_adjustments_through_warp_and_cover_edits() {
    use photocraft_color::{BlendMode, PixelFormat};
    use photocraft_doc::Layer;

    for case in ["multiply", "normal", "hidden"] {
        for grid in [true, false] {
            let mut e = Layer::raster("empty", PixelFormat::RGBA8);
            e.visible = case != "hidden";
            let eid = e.id;
            let mut t = Layer::raster("upper", PixelFormat::RGBA8);
            t.visible = false;
            t.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(27, 35, 28, 36), &[0., 1., 0., 1.]);
            let top = t.id;
            let (doc, red) = red_under(29, 37, vec![e, invert(), t]);
            let mut app = select_red(doc, red);
            let ctx = app.ctx().clone();
            PhotocraftApp::setup_context(&ctx, Default::default());
            crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
            let tx = open(&app).id;
            let mut frame = Submitted::default();
            for phase in if grid { ["open", "clip", "warp", "back"] } else { ["open", "clip", "show", "hide"] } {
                let prior = app.session.active().unwrap().revision;
                let multiply = case != "normal";
                match phase {
                    "clip" => edit_above_red(
                        &mut app,
                        red,
                        if multiply { json!({"layer":eid.0,"clipped":true,"blend":"Multiply"}) } else { json!({"layer":eid.0,"clipped":true}) },
                    ),
                    "warp" => {
                        crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
                    }
                    "back" => {
                        app.run("edit.undo", json!({})).unwrap();
                    }
                    "show" | "hide" => edit_above_red(&mut app, red, json!({"layer":top.0,"visible":phase=="show"})),
                    _ => {}
                }
                end_if_left(&mut app);
                follow_edits(&mut app);
                let st = app.session.active().unwrap();
                assert_eq!(st.revision != prior, matches!(phase, "clip" | "show" | "hide"));
                let d = st.doc.clone();
                assert_eq!(st.selected_layers(), &[red]);
                assert!(d.selection.is_none() && open(&app).target.is_none());
                assert_eq!(open(&app).id, tx);
                assert_eq!(open(&app).session.warp().is_some(), phase == "warp");
                assert_eq!(quad_of(open(&app)), corners([0., 0., 29., 37.]));
                assert_eq!(d.layer(eid).unwrap().clipped, phase != "open");
                assert_eq!(d.layer(eid).unwrap().blend, if phase != "open" && multiply { BlendMode::Multiply } else { BlendMode::Normal });
                assert_eq!(d.layer(top).unwrap().visible, phase == "show");
                let original = photocraft_compose::flatten(&d).to_rgba8();
                let expected = original.pixels.as_chunks::<4>().0;
                let actual = frame.picture(&mut app, phase, 1, phase == "show");
                assert!(actual == expected, "{case}/{grid}/{phase}");
            }
        }
    }
}

/// The two stored frames of an independent-soft-group case: the start frame and the enable frame.
type SoftGroupFrames = (Option<Vec<[u8; 4]>>, Option<Vec<[u8; 4]>>);

/// Store the start/enable frames and check a half-opacity frame's exact modulation against the
/// same full-strength frame, returning the two stored frames.
fn record_soft_group_frame(step: &str, tint: u8, image: Vec<[u8; 4]>, initial: Option<Vec<[u8; 4]>>, full: Option<Vec<[u8; 4]>>) -> SoftGroupFrames {
    if step == "start" {
        return (Some(image), full);
    }
    if step == "enable" {
        return (initial, Some(image));
    }
    if tint != 255 {
        let reference = if step == "half" { full.as_ref().unwrap() } else { initial.as_ref().unwrap() };
        assert!(image.iter().zip(reference).all(|(p, q)| *p == q.map(|x| ((u16::from(x) * 128 + 127) / 255) as u8)));
    }
    (initial, full)
}

/// The fixed labels of one independent-soft-group step.
struct SoftGroupStep<'a> {
    step: &'a str,
    prior: u64,
    tx: u64,
    red: photocraft_doc::LayerId,
    group: photocraft_doc::LayerId,
    opacity: bool,
    linked: bool,
    pixel: bool,
    path: &'a photocraft_doc::Path,
}

/// The full state of one independent-soft-group step: revision, selection, mask settings,
/// active box and quad. Preserves every original assertion and message.
fn check_soft_group_step(app: &PhotocraftApp, d: &photocraft_doc::Document, c: SoftGroupStep<'_>) {
    let SoftGroupStep { step, prior, tx, red, group, opacity, linked, pixel, path } = c;
    let st = app.session.active().unwrap();
    let l = d.layer(red).unwrap();
    let mask = l.vector_mask.as_ref().unwrap();
    assert_eq!(l.opacity, if matches!(step, "half" | "disable") { 0.5 } else { 1. });
    assert_eq!(mask.enabled, !opacity || matches!(step, "enable" | "half"));
    assert!(mask.density == 1. && mask.feather == 0. && mask.path == *path);
    assert_eq!(mask.linked, pixel || linked);
    assert_eq!(l.mask.is_some(), pixel);
    if let Some(m) = &l.mask {
        assert!(m.enabled && m.linked == linked);
        assert!((0..37).all(|y| (0..29).all(|x| m.surface.sample_channel(x, y, 0) == 1.)));
    }
    assert_eq!(st.revision != prior, !matches!(step, "start" | "left" | "return"));
    assert!(d.selection.is_none() && open(app).target.is_none() && !open(app).selection);
    assert_eq!(d.layer(group).unwrap().opacity, 0.26);
    assert_eq!(st.selected_layers(), &[red]);
    assert_eq!(open(app).layer, red.0);
    assert_eq!(open(app).id, tx);
    let dx = if step == "left" { -1. } else { 0. };
    assert_eq!(quad_of(open(app)), corners([dx, 0., 29. + dx, 37.]));
}

#[test]
fn an_independent_soft_group_keeps_an_unlinked_mask_at_the_document_position() {
    use photocraft_doc::{Path, Subpath, VectorMask};

    for threshold in [false, true] {
        for case in ["vector", "pixel", "opacity"] {
            let pixel = case == "pixel";
            let opacity = case == "opacity";
            let (source, red, group) = fractional_window(threshold);
            let mut doc = (*source.session.active().unwrap().doc).clone();
            let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
            doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { linked: true, enabled: !opacity, ..VectorMask::new(path.clone()) });
            let mut app = select_red(doc, red);
            if pixel {
                app.run("layer.layerMask.revealAll", json!({"layer":red.0})).unwrap();
                app = select_red((*app.session.active().unwrap().doc).clone(), red);
            }
            let ctx = app.ctx().clone();
            PhotocraftApp::setup_context(&ctx, Default::default());
            crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
            let tx = open(&app).id;
            let mut frame = Submitted::default();
            let mut initial: Option<Vec<[u8; 4]>> = None;
            let mut full: Option<Vec<[u8; 4]>> = None;
            let sequence: &[&str] = if opacity { &["start", "enable", "half", "disable", "restore", "left", "return"] } else { &["start", "unlink", "relink"] };
            for &step in sequence {
                let prior = app.session.active().unwrap().revision;
                let linked = step != "unlink";
                if matches!(step, "left" | "return") {
                    move_box(&mut app, if step == "left" { -1. } else { 1. }, 0.);
                } else if matches!(step, "half" | "restore") {
                    edit_above_red(&mut app, red, json!({"layer":red.0,"opacity":if step=="half"{0.5}else{1.0}}));
                } else if matches!(step, "enable" | "disable") {
                    edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":red.0,"enabled":step=="enable"}));
                } else if step != "start" {
                    let cmd = if pixel { "layer.layerMask.linked" } else { "layer.vectorMask.edit" };
                    edit_red_command(&mut app, red, cmd, json!({"layer":red.0,"linked":linked}));
                }
                end_if_left(&mut app);
                follow_edits(&mut app);
                let d = app.session.active().unwrap().doc.clone();
                check_soft_group_step(&app, &d, SoftGroupStep { step, prior, tx, red, group, opacity, linked, pixel, path: &path });
                let dx = if step == "left" { -1. } else { 0. };
                let mut cold = select_red((*d).clone(), red);
                let c = cold.ctx().clone();
                PhotocraftApp::setup_context(&c, Default::default());
                crate::menus::invoke(&mut cold, &c, "edit.freeTransform", json!({})).unwrap();
                if step == "left" {
                    move_box(&mut cold, dx, 0.);
                }
                let tint = if matches!(step, "half" | "disable") { 128 } else { 255 };
                let image = frame.modulated_picture(&mut app, step, 1, false, tint);
                let fresh = Submitted::default().modulated_picture(&mut cold, step, 1, false, tint);
                assert!(image == fresh, "{threshold} {case} {step}");
                if step == "left" {
                    commit(&mut cold);
                }
                let direct = photocraft_compose::flatten(&cold.session.active().unwrap().doc).to_rgba8();
                for (p, &[r, g, b, a]) in image.iter().zip(direct.pixels.as_chunks::<4>().0) {
                    assert_eq!(p[3], a, "{threshold} {case} {step}");
                    // Half opacity tints an already quantized image. Check
                    // its exact modulation against the same full-strength frame.
                    if tint == 255 || threshold {
                        assert_eq!(*p, Color32::from_rgba_unmultiplied(r, g, b, a).to_array(), "{threshold} {case} {step}");
                    }
                }
                (initial, full) = record_soft_group_frame(step, tint, image, initial, full);
            }
        }
    }
}

#[test]
fn a_drag_near_the_budget_uses_the_planned_work_grid() {
    use craft::behavior::geometry::Homography;
    use craft::imaging::ui::transform_preview::{PreviewTextures, StylePlan, StyledFrame, StyledSource, resample};
    let mut group = inversion_window(1.);
    group.opacity = 0.26;
    let (doc, red) = red_under(800, 800, vec![group]);
    let mut app = select_red(doc, red);
    let ctx = app.ctx().clone();
    PhotocraftApp::setup_context(&ctx, Default::default());
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    let before = *open(&app).session.state();
    // One drag fits on the original grid only without the style
    // margin. The smaller visible area still fits with the margin.
    for (id, dx) in [(1, 120.), (2, 160.)] {
        let from = *open(&app).session.state();
        let to = before.moved(Vec2::new(dx, 0.));
        let gesture = GestureId::new(id);
        let apply = |app: &mut PhotocraftApp, event| {
            let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Box(event), 0.);
        };
        apply(&mut app, EditEvent::begin(gesture, Mixed::Same(from), "Translate".into(), None));
        apply(&mut app, EditEvent::update(gesture, to));
        for drag in [true, false] {
            if !drag {
                apply(&mut app, EditEvent::commit(gesture, Mixed::Same(from), to));
            }
            super::clip::prepare_translation(&mut app, 1.);
            let t = open(&app);
            assert_eq!(t.session.dragging(), drag);
            let source = super::clip::ClipSource::new(&app).unwrap();
            let pv = app.transform_preview.as_ref().unwrap();
            let frame = StyledFrame::new(&pv.textures, t.session.quad(), [800, 800], 1.);
            let budget = frame.budget.pixels(source.pixel_cost_ns(), drag);
            let plan = StylePlan::new(frame.quad, frame.canvas, frame.zoom, budget, |s| source.reach(s)).unwrap();
            assert_eq!(plan.scale < 1., drag && id == 1);
            let level = PreviewTextures::choose(plan.scale as f32, frame.quad_scale, frame.nearest).level;
            let (image, uv) = frame.textures.level_image(level).unwrap();
            let scaled = frame.quad.map(|p| Point::new(p.x * plan.scale, p.y * plan.scale));
            let inverse = Homography::unit_to_quad(scaled).unwrap().inverse().unwrap();
            let content = resample(&image, uv, &inverse, scaled[0].midpoint(scaled[2]), plan.content, frame.nearest);
            let shown = source.compose(&plan, &content).unwrap();
            let x = ((dx + 2.5) * plan.scale).floor() as i32 - plan.shown.x0;
            let y = (100.5 * plan.scale).floor() as i32 - plan.shown.y0;
            assert_eq!(shown[(x as usize, y as usize)], Color32::RED);
        }
    }
}

#[test]
fn a_large_translated_frame_keeps_the_bare_source_until_it_returns() {
    use craft::imaging::ui::transform_preview::StyledBudget;
    let side = (StyledBudget::MIN_PIXELS.sqrt()) as u32;
    for width in [side, side + 1] {
        let mut g = inversion_window(1.);
        g.opacity = 0.26;
        let group = g.id;
        let (doc, red) = red_under(width, side, vec![g]);
        let mut app = transform_red(doc, red);
        let initial = *open(&app).session.state();
        let start = moving_image(&app);
        let direct = width == side;
        let mut previous = start.clone();
        for (n, (dx, zoom)) in [(width as f64 - 3., 1.), (1., 1.), (1., 1.), (1., 1.), (1., 0.5), (1., 1.), (1., 1.), (0., 1.)].into_iter().enumerate() {
            if n == 2 {
                edit_above_red(&mut app, red, json!({"layer":group.0,"opacity":0.30}));
            }
            if n == 3 || n == 6 {
                edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":group.0,"density":if n==3{40}else{100}}));
            }
            if matches!(n, 0 | 1 | 7) {
                box_events(&mut app, n as u64 + 1, &[initial.moved(Vec2::new(dx, 0.))]);
                settle(&mut app);
            }
            end_if_left(&mut app);
            follow_edits(&mut app);
            super::clip::prepare_translation(&mut app, zoom);
            let now = moving_image(&app);
            let changed = !Arc::ptr_eq(&previous, &now);
            eprintln!("Large width={width} step={n} changed={changed} zoom={zoom} dx={dx}");
            if n == 0 {
                assert_eq!(changed, !direct);
            }
            if !direct && n != 0 {
                assert_eq!(changed, dx == 0.);
            }
            if dx == 0. {
                let doc = app.session.active().unwrap().doc.clone();
                let fresh = transform_red((*doc).clone(), red);
                assert!(now.pixels == moving_image(&fresh).pixels && now.pixels != start.pixels);
            } else {
                let (shown, plan) = super::draw::styled_composite(&app, zoom).unwrap();
                assert_eq!(plan.scale, f64::from(zoom));
                if zoom == 1. {
                    let mut expected = transform_red((*app.session.active().unwrap().doc).clone(), red);
                    move_box(&mut expected, dx, 0.);
                    commit(&mut expected);
                    let actual = photocraft_compose::flatten(&expected.session.active().unwrap().doc).to_rgba8();
                    for (iy, row) in shown.pixels.chunks_exact(shown.size[0]).enumerate() {
                        let off = (plan.shown.y0 as usize + iy) * width as usize + plan.shown.x0 as usize;
                        assert!(
                            row.iter().map(|c| c.to_array()).eq(actual.pixels.as_chunks::<4>().0[off..off + row.len()].iter().copied()),
                            "width={width}, step={n}, row={iy}"
                        );
                    }
                }
            }
            previous = now;
        }
    }
}

/// The fixed context of one transparent-member render's phases.
struct MemberPhase<'a> {
    ctx: &'a egui::Context,
    frame: Submitted,
    dx: i32,
    off: i32,
    oy: i32,
    red: photocraft_doc::LayerId,
    tx: u64,
    rev: u64,
    before: [[f64; 2]; 4],
}

/// Every phase of one transparent-member render, including the warp pass's image, budget and
/// mesh checks: the same command order, state assertions, quad checks, repeated read and frames.
fn transparent_member_phase_images(app: &mut PhotocraftApp, c: MemberPhase<'_>) -> Vec<(&'static str, Vec<[u8; 4]>)> {
    let (ctx, mut frame, dx, off, oy, red, tx, rev, before) = (c.ctx, c.frame, c.dx, c.off, c.oy, c.red, c.tx, c.rev, c.before);
    let mut frames = vec![];
    for phase in ["initial", "translated", "warp", "back"] {
        if phase == "translated" && dx != 0 {
            let q = open(app).session.state().moved(Vec2::new(dx as f64, 0.));
            box_events(app, 1, &[q]);
            settle(app);
        }
        if phase == "warp" {
            crate::menus::invoke(app, ctx, "edit.transform.warp", json!({})).unwrap();
        }
        if phase == "back" {
            app.run("edit.undo", json!({})).unwrap();
        }
        end_if_left(app);
        follow_edits(app);
        let st = app.session.active().unwrap();
        assert_eq!(st.selected_layers(), &[red]);
        assert_eq!(st.revision, rev);
        assert!(st.doc.selection.is_none() && open(app).target.is_none() && !open(app).selection);
        assert_eq!(open(app).id, tx);
        assert_eq!(open(app).session.warp().is_some(), phase == "warp");
        let delta = if phase == "initial" { 0. } else { dx as f64 };
        assert_eq!(quad_of(open(app)), before.map(|[x, y]| [x + delta, y]));
        let shown = frame.read(app, phase);
        if phase == "warp" {
            use craft::imaging::ui::transform_preview::{StyledFrame, StyledSource};
            let pv = app.transform_preview.as_ref().unwrap();
            let t = open(app);
            let source = super::clip::ClipSource::new(app).unwrap();
            let f = StyledFrame::new(&pv.textures, t.session.quad(), [29, 37], 1.);
            assert!(!t.session.dragging());
            let budget = f.budget.pixels(source.pixel_cost_ns(), t.session.dragging());
            let (image, uv) = pv.textures.level_image(0).unwrap();
            assert_eq!(image.size, [(29 - off) as usize, (37 - oy) as usize]);
            assert!(image.pixels.len() as f64 <= budget && uv == [1., 1.]);
            if dx == 0 {
                let (mesh, uv) = pv.clip.as_ref().unwrap().mesh_texture().unwrap().level_image(0).unwrap();
                assert_eq!(uv, [1., 1.]);
                assert_eq!(mesh.size, image.size);
            }
            eprintln!("T uv={uv:?} size={:?} budget={budget} scale={} filter={:?}", image.size, f.quad_scale, t.session.interpolation());
        }
        assert!(shown == frame.read(app, phase));
        frames.push((phase, shown));
    }
    frames
}

#[test]
fn a_transparent_member_keeps_document_adjustments_in_their_own_coordinates() {
    use photocraft_color::{BlendMode, PixelFormat};
    use photocraft_doc::Layer;
    let mut errors = vec![];
    for (off, oy, dx, group) in [(1, 0, 0, false), (0, 0, 1, false), (0, 0, 17, true), (0, 0, 0, false), (0, 0, 0, true), (1, 3, 0, false), (0, 2, 0, false)] {
        let mut e = Layer::raster("empty", PixelFormat::RGBA8);
        e.clipped = true;
        e.blend = BlendMode::Multiply;
        let eid = e.id;
        let mut layers = vec![e];
        if group {
            layers.push(inversion_window(1.));
        }
        let (mut doc, red) = red_under(29, 37, layers);
        if off != 0 || oy != 0 {
            let s = doc.layer_mut(red).unwrap().surface_mut().unwrap();
            *s = photocraft_raster::Surface::new(PixelFormat::RGBA8);
            s.fill_rect(photocraft_geom::Rect::new(off, oy, 29, 37), &[1., 0., 0., 1.]);
        }
        let mut setup = select_red(doc, eid);
        if !group {
            setup.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
            let i = &setup.session.active().unwrap().doc.layers[2];
            let id = i.id;
            assert!(i.mask.as_ref().unwrap().enabled);
            setup.run("layer.layerMask.delete", json!({})).unwrap();
            setup.run("layer.setProps", json!({"layer":id.0,"blend":"Dissolve","opacity":0.5})).unwrap();
        }
        setup.run("layer.select", json!({"layer":red.0})).unwrap();
        let d = setup.session.active().unwrap().doc.clone();
        let ls = &d.layers;
        assert_eq!(ls.len(), 3);
        assert_eq!((ls[0].id, ls[1].id), (red, eid));
        assert!(ls[1].clipped && ls[1].visible && ls[1].blend == BlendMode::Multiply && ls[1].surface().unwrap().tile_count() == 0);
        let adj = if group {
            assert!(ls[2].blend == BlendMode::PassThrough && ls[2].opacity == 1. && ls[2].vector_mask.as_ref().unwrap().feather == 1.);
            &ls[2].children().unwrap()[0]
        } else {
            assert!(ls[2].opacity == 0.5 && ls[2].blend == BlendMode::Dissolve);
            &ls[2]
        };
        assert!(
            matches!(adj.content, LayerContent::Adjustment(photocraft_doc::Adjustment::Invert))
                && adj.mask.is_none()
                && adj.vector_mask.is_none()
                && !adj.clipped
                && adj.visible
        );
        for run in ["first", "cold"] {
            let mut app = select_red((*d).clone(), red);
            let ctx = app.ctx().clone();
            PhotocraftApp::setup_context(&ctx, Default::default());
            crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
            let tx = open(&app).id;
            let rev = app.session.active().unwrap().revision;
            let frame = Submitted::default();
            let original = photocraft_compose::flatten(&d).to_rgba8();
            let before = quad_of(open(&app));
            eprintln!("T setup {off}+{oy} {dx} {group} {run} bounds={before:?} ids={red:?}/{eid:?}/{:?} adj={:?}", ls[2].id, adj.id);
            assert_eq!(before, corners([off as f64, oy as f64, 29., 37.]));
            let frames = transparent_member_phase_images(&mut app, MemberPhase { ctx: &ctx, frame, dx, off, oy, red, tx, rev, before });
            let current = if dx != 0 {
                commit(&mut app);
                let after = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
                app.run("edit.undo", json!({})).unwrap();
                let st = app.session.active().unwrap();
                assert!(st.doc.layers == d.layers && st.doc.selection == d.selection && st.selected_layers() == [red]);
                assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == original.pixels);
                Some(after)
            } else {
                None
            };
            for (phase, shown) in frames {
                let expected = if phase == "initial" { &original } else { current.as_ref().unwrap_or(&original) }.pixels.as_chunks::<4>().0;
                let mut diff = [0usize; 5];
                for (a, b) in shown.iter().zip(expected) {
                    let c = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_array();
                    diff[0] += usize::from(*a != c);
                    diff[1] += usize::from(a[3] != b[3]);
                    diff[2] += usize::from(a[3] > 0 && a[..3] != b[..3]);
                    diff[3] += usize::from(b[3] > 0 && a[..3] != b[..3]);
                    diff[4] += usize::from(a[3] > 0 && b[3] > 0 && a[..3] != b[..3]);
                }
                let spots = |v: &[[u8; 4]]| [9, 25].map(|x| v[x + 9 * 29]);
                eprintln!("T {off}+{oy}/{dx}/{group}/{run} {phase} diff={diff:?} image={:?} doc={:?}", spots(&shown), spots(expected));
                if diff[0] != 0 {
                    errors.push((off, oy, dx, group, run, phase, diff));
                }
            }
        }
    }
    assert!(errors.is_empty(), "{errors:?}");
}

#[test]
fn stationary_coverage_survives_tint_and_cover_edits() {
    use photocraft_doc::{Path, Subpath, VectorMask};

    for case in ["vector", "pixel", "cover"] {
        let (source, red, _) = fractional_window(false);
        let mut doc = (*source.session.active().unwrap().doc).clone();
        let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
        doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { linked: true, enabled: true, ..VectorMask::new(path) });
        let mut top = photocraft_doc::Layer::raster("top", photocraft_color::PixelFormat::RGBA8);
        top.visible = false;
        let cover = top.id;
        if case == "cover" {
            doc.layers.push(top);
        }
        let mut app = select_red(doc, red);
        let pixel = case == "pixel";
        if pixel {
            app.run("layer.layerMask.revealAll", json!({"layer":red.0})).unwrap();
            app = select_red((*app.session.active().unwrap().doc).clone(), red);
        }
        let ctx = app.ctx().clone();
        PhotocraftApp::setup_context(&ctx, Default::default());
        crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
        let tx = open(&app).id;
        let mut frame = Submitted::default();
        for step in ["start", "enter", "unlink", "density", "reset", "relink", "leave"] {
            let linked = !matches!(step, "unlink" | "density" | "reset");
            let enter = step == "enter";
            match step {
                "enter" | "leave" if case == "cover" => edit_above_red(&mut app, red, json!({"layer":cover.0,"visible":enter})),
                "enter" | "leave" => edit_above_red(&mut app, red, json!({"layer":red.0,"opacity":if enter{0.5}else{1.0}})),
                "unlink" | "relink" => {
                    let cmd = if pixel { "layer.layerMask.linked" } else { "layer.vectorMask.edit" };
                    edit_red_command(&mut app, red, cmd, json!({"layer":red.0,"linked":linked}));
                }
                "density" | "reset" => {
                    edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":red.0,"density":if step=="density"{40}else{100}}))
                }
                _ => {}
            }
            end_if_left(&mut app);
            follow_edits(&mut app);
            let st = app.session.active().unwrap();
            let d = st.doc.clone();
            let l = d.layer(red).unwrap();
            let mask = l.vector_mask.as_ref().unwrap();
            assert!(mask.enabled && mask.linked == (pixel || linked));
            assert_eq!(mask.density, if step == "density" { 0.4 } else { 1. });
            if pixel {
                assert_eq!(l.mask.as_ref().unwrap().linked, linked);
            }
            assert_eq!(open(&app).id, tx);
            assert_eq!(st.selected_layers(), &[red]);
            assert_eq!(quad_of(open(&app)), corners([0., 0., 29., 37.]));
            let mut cold = transform_red((*d).clone(), red);
            let c = cold.ctx().clone();
            PhotocraftApp::setup_context(&c, Default::default());
            let tint = if linked && l.opacity == 0.5 { 128 } else { 255 };
            let image = frame.modulated_picture(&mut app, step, 1, false, tint);
            let fresh = Submitted::default().modulated_picture(&mut cold, step, 1, false, tint);
            assert!(image == fresh, "{case} {step}");
            let direct = photocraft_compose::flatten(&d).to_rgba8();
            for (p, &[r, g, b, a]) in image.iter().zip(direct.pixels.as_chunks::<4>().0) {
                assert_eq!(p[3], a, "{case} {step}");
                if l.opacity == 1. {
                    assert_eq!(*p, Color32::from_rgba_unmultiplied(r, g, b, a).to_array(), "{case} {step}");
                }
            }
        }
    }
}

#[test]
fn the_minimum_drag_budget_still_includes_the_sampling_margin() {
    use craft::behavior::geometry::Homography;
    use craft::imaging::ui::transform_preview::{PreviewTextures, StylePlan, StyledFrame, StyledSource, resample};
    // Seven adjustments reach the minimum dragging budget. Accounting
    // for the sampling border reduces only the first drag, even though
    // both base textures fit within the direct sampler’s area limit.
    for dx in [17., 18.] {
        let mut group = inversion_window(1.);
        group.opacity = 0.26;
        for _ in 1..7 {
            group.children_mut().unwrap().push(invert());
        }
        let layers = group.children().unwrap();
        assert_eq!(layers.len(), 7);
        assert!(layers.iter().all(|l| l.visible
            && l.opacity == 1.
            && l.blend == photocraft_color::BlendMode::Normal
            && l.mask.is_none()
            && l.vector_mask.is_none()
            && !photocraft_compose::effects::has_effects(l)));
        let (doc, red) = red_under(500, 500, vec![group]);
        // Keep an independent, unadjusted texture for resampling at
        // exactly the plan used by the live preview.
        let mut bare = transform_red(doc.clone(), red);
        move_box(&mut bare, dx, 0.);
        super::clip::prepare_translation(&mut bare, 0.5);
        let mut app = transform_red(doc, red);
        let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Interpolation(Interpolation::Bilinear), 0.);
        assert!(open(&app).session.interpolation() == Interpolation::Bilinear);
        let before = *open(&app).session.state();
        let to = before.moved(Vec2::new(dx, 0.));
        let gesture = GestureId::new(1);
        let apply = |app: &mut PhotocraftApp, event| {
            let _ = app.ui.transform.as_mut().unwrap().session.apply(TransformEdit::Box(event), 0.);
        };
        apply(&mut app, EditEvent::begin(gesture, Mixed::Same(before), "Translate".into(), None));
        apply(&mut app, EditEvent::update(gesture, to));
        for drag in [true, false] {
            if !drag {
                apply(&mut app, EditEvent::commit(gesture, Mixed::Same(before), to));
            }
            super::clip::prepare_translation(&mut app, 1.);
            let t = open(&app);
            assert_eq!(t.session.dragging(), drag);
            let source = super::clip::ClipSource::new(&app).unwrap();
            let pv = app.transform_preview.as_ref().unwrap();
            let frame = StyledFrame::new(&pv.textures, t.session.quad(), [500, 500], 1.);
            let budget = frame.budget.pixels(source.pixel_cost_ns(), drag);
            let plan = StylePlan::new(frame.quad, frame.canvas, frame.zoom, budget, |s| source.reach(s)).unwrap();
            assert_eq!(plan.scale < 1., drag && dx == 17.);

            let scaled = frame.quad.map(|p| Point::new(p.x * plan.scale, p.y * plan.scale));
            let inverse = Homography::unit_to_quad(scaled).unwrap().inverse().unwrap();
            let render = |app: &PhotocraftApp| {
                let pv = app.transform_preview.as_ref().unwrap();
                let level = PreviewTextures::choose(plan.scale as f32, frame.quad_scale, false).level;
                let (image, uv) = pv.textures.level_image(level).unwrap();
                let content = resample(&image, uv, &inverse, scaled[0].midpoint(scaled[2]), plan.content, false);
                super::clip::ClipSource::new(app).unwrap().compose(&plan, &content).unwrap()
            };
            let actual = render(&app);
            let expected = render(&bare);
            eprintln!("W7 dx={dx} drag={drag} scale={} different={}", plan.scale, actual.pixels.iter().zip(&expected.pixels).filter(|(a, b)| a != b).count());
            assert!(actual == expected, "{dx} {drag}");
            assert_eq!(pv.clip.as_ref().unwrap().carries_adjustments(), plan.scale == 1.);
        }
    }
}

#[test]
fn returning_from_a_bare_translation_uses_the_original_texels_and_live_adjustments() {
    use photocraft_geom::Rect;
    let (source, red, group) = fractional_window(false);
    let mut doc = (*source.session.active().unwrap().doc).clone();
    let s = doc.layer_mut(red).unwrap().surface_mut().unwrap();
    for y in 0..37 {
        let c = [(y % 3) as f32 / 2., (y % 7) as f32 / 7., 0.4, (y + 1) as f32 / 38.];
        s.fill_rect(Rect::new(0, y, 29, y + 1), &c);
    }
    let mut app = transform_red(doc, red);
    let original = moving_image(&app);
    let initial = *open(&app).session.state();
    let tx = open(&app).id;
    for (i, zoom) in [0.5, 1., 0.5].into_iter().enumerate() {
        let translated = initial.moved(Vec2::new(2., 0.));
        box_events(&mut app, i as u64 + 1, &[translated]);
        settle(&mut app);
        super::clip::prepare_translation(&mut app, 0.5);
        if i == 0 {
            edit_above_red(&mut app, red, json!({"layer":group.0,"opacity":0.30}));
        } else {
            edit_red_command(&mut app, red, "layer.vectorMask.edit", json!({"layer":group.0,"density":if i==1{40}else{100}}));
        }
        super::clip::prepare_translation(&mut app, 0.5);
        let pv = app.transform_preview.as_ref().unwrap();
        let (bare, uv) = pv.textures.level_image(0).unwrap();
        let held = pv.doc.layer(red).unwrap().surface().unwrap();
        let (area, limit) = pv.clip.as_ref().unwrap().frame();
        let read = super::preview::read_surface(held, area, limit);
        assert_eq!(uv, read.base_uv);
        assert!(bare.pixels == read.image.pixels && bare.pixels != original.pixels);
        let fresh = transform_red((*app.session.active().unwrap().doc).clone(), red);
        if zoom == 1. {
            super::clip::prepare_translation(&mut app, zoom);
            assert!(moving_image(&app).pixels == moving_image(&fresh).pixels);
        }
        app.run("edit.undo", json!({})).unwrap();
        assert_eq!(open(&app).session.quad(), initial.quad);
        assert_eq!(open(&app).id, tx);
        super::clip::prepare_translation(&mut app, zoom);
        assert!(moving_image(&app).pixels == moving_image(&fresh).pixels);
    }
}

#[test]
fn a_deferred_adjustment_keeps_resolved_coverage_on_the_document_grid() {
    use photocraft_color::{BlendMode, PixelFormat};
    use photocraft_doc::{Adjustment, Layer};

    for threshold in [false, true] {
        let mut e = Layer::raster("empty", PixelFormat::RGBA8);
        e.clipped = true;
        e.blend = BlendMode::Multiply;
        let g = inversion_window(1.);
        let id = g.id;
        let (doc, red) = red_under(29, 37, vec![e, g]);
        let mut setup = select_red(doc, id);
        if threshold {
            setup.run("layer.newAdjustmentLayer.threshold", json!({"level":100})).unwrap();
            let th = setup.session.active().unwrap().active_layer.unwrap();
            setup.run("layer.layerMask.delete", json!({})).unwrap();
            setup.run("layer.moveTo", json!({"layer":th.0,"target":id.0,"position":"above"})).unwrap();
        }
        setup.run("layer.vectorMask.edit", json!({"layer":id.0,"density":50})).unwrap();
        setup.run("layer.setProps", json!({"layer":id.0,"opacity":0.45})).unwrap();
        let d = setup.session.active().unwrap().doc.clone();
        let group = &d.layers[2];
        assert_eq!(group.id, id);
        assert_eq!(group.opacity, 0.45);
        assert_eq!(group.vector_mask.as_ref().unwrap().density, 0.5);
        assert!(group.children().unwrap()[0].mask.is_none());
        if threshold {
            assert!(matches!(d.layers[3].content,LayerContent::Adjustment(Adjustment::Threshold{level}) if level==100./255.));
            assert!(d.layers[3].mask.is_none());
        }
        let original = photocraft_compose::flatten(&d).to_rgba8();
        for moved in [false, true] {
            let mut app = select_red((*d).clone(), red);
            let ctx = app.ctx().clone();
            PhotocraftApp::setup_context(&ctx, Default::default());
            crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
            let mut frame = Submitted::default();
            assert!(frame.read(&mut app, "start") == original.pixels.as_chunks::<4>().0);
            if moved {
                move_box(&mut app, 1., 0.);
                let shown = frame.read(&mut app, "shift");
                commit(&mut app);
                let expected = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
                assert!(shown == expected.pixels.as_chunks::<4>().0);
                app.run("edit.undo", json!({})).unwrap();
                assert!(app.session.active().unwrap().doc.layers == d.layers);
            } else {
                crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
                for step in ["warp", "cached"] {
                    assert!(frame.read(&mut app, step) == original.pixels.as_chunks::<4>().0);
                }
                app.run("edit.undo", json!({})).unwrap();
                assert!(frame.read(&mut app, "restored") == original.pixels.as_chunks::<4>().0);
            }
        }
    }
}

#[test]
fn a_linked_feather_meets_the_document_edge_after_moving_past_a_static_pixel_mask() {
    use photocraft_doc::{Path, Subpath, VectorMask};
    for feather in [1., 0.] {
        let (source, red, _) = fractional_window(false);
        let mut doc = (*source.session.active().unwrap().doc).clone();
        let path = Path::new(vec![Subpath::polygon(&[(-1., 0.), (28., 0.), (28., 37.), (-1., 37.)])]);
        doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask { linked: true, feather, ..VectorMask::new(path.clone()) });
        let mut setup = select_red(doc, red);
        setup.run("layer.layerMask.revealAll", json!({"layer":red.0})).unwrap();
        let mut app = transform_red((*setup.session.active().unwrap().doc).clone(), red);
        let mut frame = Submitted::default();
        frame.read(&mut app, "initial");
        edit_above_red(&mut app, red, json!({"layer":red.0,"opacity":0.5}));
        frame.modulated_picture(&mut app, "half", 1, false, 128);
        edit_red_command(&mut app, red, "layer.layerMask.linked", json!({"layer":red.0,"linked":false}));
        let before = app.session.active().unwrap().doc.clone();
        let layer = before.layer(red).unwrap();
        assert!(layer.mask.as_ref().is_some_and(|m| m.enabled && !m.linked));
        assert!(layer.vector_mask.as_ref().is_some_and(|m| m.enabled && m.linked && m.path == path));
        let rest = frame.read(&mut app, "unlink");
        move_box(&mut app, 1., 0.);
        let moved = frame.read(&mut app, "move");
        let first = moving_image(&app);
        move_box(&mut app, 1., 0.);
        frame.read(&mut app, "farther");
        assert!(Arc::ptr_eq(&first, &moving_image(&app)));
        move_box(&mut app, -2., 0.);
        assert_eq!(rest, frame.read(&mut app, "return"));
        move_box(&mut app, 1., 0.);
        assert_eq!(moved, frame.read(&mut app, "again"));
        commit(&mut app);
        let doc = &app.session.active().unwrap().doc;
        let v = doc.layer(red).unwrap().vector_mask.as_ref().unwrap();
        assert!(v.path == path.transform(&photocraft_geom::Affine::translate(1., 0.)));
        let rgba = photocraft_compose::flatten(doc).to_rgba8();
        for (p, q) in moved.iter().zip(rgba.pixels.as_chunks::<4>().0) {
            assert_eq!(p[3], q[3]);
        }
        app.run("edit.undo", json!({})).unwrap();
        assert!(app.session.active().unwrap().doc.layers == before.layers);
    }
}

#[test]
fn adding_a_style_keeps_the_stationary_mask_after_the_adjustment_is_hidden() {
    use photocraft_doc::{Path, Subpath, VectorMask};
    let (source, red, group) = fractional_window(false);
    let mut doc = (*source.session.active().unwrap().doc).clone();
    let base = doc.layer_mut(red).unwrap();
    base.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(3, 0, 23, 37), &[0.; 4]);
    let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
    base.vector_mask = Some(VectorMask::new(path));
    let mut setup = select_red(doc, red);
    setup.run("layer.vectorMask.edit", json!({"layer":red.0,"linked":false})).unwrap();
    let mut app = transform_red((*setup.session.active().unwrap().doc).clone(), red);
    let mut frame = Submitted::default();
    for step in ["start", "hide", "stroke"] {
        match step {
            "hide" => edit_above_red(&mut app, red, json!({"layer":group.0,"visible":false})),
            "stroke" => edit_red_command(&mut app, red, "layer.layerStyle.stroke", json!({"layer":red.0,"position":"outside","size":3,"color":"#00ff00"})),
            _ => {}
        }
        let doc = &app.session.active().unwrap().doc;
        let base = doc.layer(red).unwrap();
        assert!(base.vector_mask.as_ref().is_some_and(|v| v.enabled && !v.linked));
        assert_eq!(photocraft_compose::effects::has_effects(base), step == "stroke");
        let rgba = photocraft_compose::flatten(doc).to_rgba8();
        let shown = frame.read(&mut app, step);
        for (p, &[r, g, b, a]) in shown.iter().zip(rgba.pixels.as_chunks::<4>().0) {
            assert_eq!(*p, Color32::from_rgba_unmultiplied(r, g, b, a).to_array(), "{step}");
        }
    }
}

#[test]
fn adjustment_group_follows_strength_while_the_raster_moves() {
    let canvas = |app: &PhotocraftApp| photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8().pixels;
    // The tiny opacity change switches mask coverage without visibly dimming the interior.
    for feather in [1.0, 0.0] {
        for (from, to) in [(1.0_f32, 0.99999_f32), (0.99999, 1.0)] {
            let mut group = inversion_window(feather);
            group.opacity = from;
            let id = group.id;
            let (doc, red) = red_under(29, 37, vec![group]);
            let mut app = transform_red(doc, red);
            let session = open(&app).id;
            let before = moving_image(&app);
            let original = canvas(&app);
            app.run("layer.setProps", json!({"layer": id.0, "opacity": to})).unwrap();
            end_if_left(&mut app);
            follow_edits(&mut app);
            assert_eq!(open(&app).id, session);
            let live = app.session.active().unwrap();
            assert_eq!(live.active_layer, Some(red));
            let image = moving_image(&app);
            let reopened = moving_image(&transform_red((*live.doc).clone(), red));
            let direct = canvas(&app);
            let edge = 9 * image.size[0];
            assert_ne!(before.pixels[edge], reopened.pixels[edge]);
            assert_eq!(before.pixels[edge + 8], reopened.pixels[edge + 8]);
            assert_eq!(image.pixels[edge], reopened.pixels[edge], "feather {feather}, {from} to {to}");
            assert!(image.pixels == reopened.pixels);
            // A hard half-pixel edge can round differently in the preview's
            // byte mask even on a fresh open. Both edges must follow the canvas.
            let green = 4 * edge + 1;
            assert_eq!(before.pixels[edge].g().cmp(&image.pixels[edge].g()), original[green].cmp(&direct[green]));
            if feather == 1.0 {
                assert!(before.pixels.iter().flat_map(|p| p.to_array()).eq(original.iter().copied()));
                assert!(image.pixels.iter().flat_map(|p| p.to_array()).eq(direct.iter().copied()));
            }

            move_box(&mut app, 0.0, 1.0);
            commit(&mut app);
            let shifted = canvas(&app);
            assert_ne!(shifted, direct);
            assert_eq!(shifted[green], direct[green]);
            app.run("edit.undo", json!({})).unwrap();
            assert_eq!(canvas(&app), direct);
        }
    }
}

#[test]
fn adjustment_group_refresh_uses_only_the_held_raster_and_participating_groups() {
    use photocraft_doc::{Layer, LayerMask};
    let below = inversion_window(1.0);
    let mut hidden = inversion_window(1.0);
    hidden.visible = false;
    let mut empty = inversion_window(1.0);
    empty.children_mut().unwrap().clear();
    let unrelated = [below.id, hidden.id, empty.id];
    let window = inversion_window(1.0);
    let id = window.id;
    let (mut doc, red) = red_under(29, 37, vec![Layer::group("outer", vec![window]), hidden, empty]);
    doc.layers.insert(0, below);
    let mut mask = LayerMask::reveal_all();
    mask.surface.fill_rect(doc.bounds(), &[0.5]);
    doc.layer_mut(red).unwrap().mask = Some(mask);
    let mut app = transform_red(doc, red);
    let initial = moving_image(&app);
    for other in unrelated {
        app.run("layer.setProps", json!({"layer": other.0, "opacity": 0.99999})).unwrap();
        follow_edits(&mut app);
        assert!(Arc::ptr_eq(&initial, &moving_image(&app)));
    }
    // The live document changes under the box. Its adjustment applies to the
    // original red, with the linked mask applied just once.
    let mut expected = (*app.session.active().unwrap().doc).clone();
    expected.layer_mut(id).unwrap().opacity = 0.99999;
    app.session
        .edit("change live ink", |doc, _| {
            let bounds = doc.bounds();
            doc.layer_mut(red).unwrap().surface_mut().unwrap().fill_rect(bounds, &[0.0, 1.0, 0.0, 1.0]);
            Ok(())
        })
        .unwrap();
    app.run("layer.setProps", json!({"layer": id.0, "opacity": 0.99999})).unwrap();
    follow_edits(&mut app);
    let fresh = moving_image(&transform_red(expected, red));
    assert!(initial.pixels != fresh.pixels);
    assert!(moving_image(&app).pixels == fresh.pixels);
}

#[test]
fn moving_texels_keep_the_feather_at_the_document_edge() {
    let (doc, red) = red_under(29, 37, vec![inversion_window(1.0)]);
    let area = photocraft_geom::Rect::new(0, 9, 12, 19);
    let (image, _) = preview_image(&doc, red, None, area, 4096, false);
    let rendered = photocraft_compose::render(&doc, area).to_rgba8();
    assert_eq!(image.pixels[0].g(), rendered.pixels[1]);
}

#[test]
fn moving_texels_keep_the_original_group_mask_coverage() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    let phase = 0.5 - 1.0 / 2048.0;
    let (l, t, r, b) = (3.0 + phase, 5.0 + phase, 133.25, 132.75);
    let mut group = Layer::group("window", vec![invert()]);
    group.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(r, b), (r, t), (l, t), (l, b)])])));
    let (mut doc, red) = red_under(143, 139, vec![group]);
    let area = photocraft_geom::Rect::new(2, 4, 138, 136);
    let mut corners = Vec::new();
    for clipped in [false, true] {
        if clipped {
            let mut hidden = Layer::raster("hidden", doc.pixel_format());
            hidden.visible = false;
            hidden.clipped = true;
            doc.layers.push(hidden);
        }
        let (image, _) = preview_image(&doc, red, None, area, 4096, false);
        let rendered = photocraft_compose::render(&doc, area).to_rgba8();
        let i = image.size[0] + 1;
        corners.push((image.pixels[i].g(), rendered.pixels[4 * i + 1]));
    }
    assert_ne!(corners[0].1, corners[1].1);
    assert!(corners.iter().all(|(preview, canvas)| preview == canvas), "preview and canvas {corners:?}");
}

/// #11486: at a reduced preview, each texel reads an adjustment's mask inside the source pixels
/// it shows, not past the edge of the box.
#[test]
fn a_reduced_preview_reads_adjustment_masks_inside_the_box() {
    let mut adjustment = invert();
    let mut mask = photocraft_doc::LayerMask::reveal_all();
    mask.surface.fill_rect(photocraft_geom::Rect::new(0, 0, 9, 1), &[0.0]);
    adjustment.mask = Some(mask);
    let (doc, red) = red_under(9, 2, vec![adjustment]);
    // Row 0 only, three source pixels per texel: the mask hides the adjustment over all of it.
    let (image, _) = preview_image(&doc, red, None, photocraft_geom::Rect::new(0, 0, 9, 1), 3, false);
    assert!(image.size[0] < 9, "the preview is reduced");
    assert!(image.pixels.iter().all(|&p| p == Color32::RED), "{:?}", image.pixels);
}

/// #11486: a Pass Through group's adjustments reach the moving layer as the canvas applies them:
/// through the group's opacity and mask, and not at all when the group renders isolated.
#[test]
fn pass_through_group_adjustments_keep_the_group_mixing() {
    #[derive(Debug, Clone, Copy)]
    enum Case {
        Plain,
        HalfFill,
        Transparent,
        LeftHalfMasked,
        RedExcluded,
        LeftHalfArtboard,
    }
    let cyan = Color32::from_rgb(0, 255, 255);
    for case in [Case::Plain, Case::HalfFill, Case::Transparent, Case::LeftHalfMasked, Case::RedExcluded, Case::LeftHalfArtboard] {
        let mut group = photocraft_doc::Layer::group("pass through", vec![invert()]);
        match case {
            Case::Plain => {}
            Case::HalfFill => group.fill_opacity = 0.5,
            Case::Transparent => group.opacity = 0.0,
            Case::LeftHalfMasked => {
                let mut mask = photocraft_doc::LayerMask::reveal_all();
                mask.surface.fill_rect(photocraft_geom::Rect::new(0, 0, 8, 16), &[0.0]);
                group.mask = Some(mask);
            }
            Case::RedExcluded => group.excluded_channels = 1,
            Case::LeftHalfArtboard => {
                if let LayerContent::Group(g) = &mut group.content {
                    let mut board = photocraft_doc::Artboard::new(photocraft_geom::Rect::new(0, 0, 8, 16));
                    board.background = photocraft_doc::ArtboardBackground::Transparent;
                    g.artboard = Some(board);
                }
            }
        }
        let (doc, red) = red_under(16, 16, vec![group]);
        let (image, _) = preview_image(&doc, red, None, photocraft_geom::Rect::new(0, 0, 16, 16), 4096, false);
        let at = |x: usize| image.pixels[4 * image.size[0] + x];
        let expected = match case {
            Case::Plain => (cyan, cyan),
            Case::HalfFill | Case::Transparent => (Color32::RED, Color32::RED),
            Case::LeftHalfMasked => (Color32::RED, cyan),
            Case::RedExcluded => (Color32::WHITE, Color32::WHITE),
            Case::LeftHalfArtboard => (cyan, Color32::RED),
        };
        assert_eq!((at(2), at(12)), expected, "{case:?}");
    }
}

#[test]
fn plain_layers_from_the_top_cover_the_moving_one() {
    use photocraft_color::BlendMode;
    use photocraft_doc::Layer;
    let px = |name: &str| Layer::raster(name, photocraft_color::PixelFormat::RGBA8);
    let covers = |layers: &[Layer], id: LayerId| {
        let mut out = Vec::new();
        covering(layers, id, &mut out, &mut Vec::new());
        out
    };
    // In a group: the group's layers over it, then the ones over the group; never the layers
    // clipped to it.
    let (below, target, mut clip, inner_top, top) = (px("below"), px("target"), px("clip"), px("inner top"), px("top"));
    clip.clipped = true;
    let (t, c, inner, tp) = (target.id, clip.id, inner_top.id, top.id);
    let mut layers = vec![below, Layer::group("group", vec![target, clip, inner_top]), top];
    assert_eq!(covers(&layers, t), [tp, inner]);
    assert_eq!(covers(&layers, c), [tp, inner], "a clipped layer: covered by what is over its clipping group");

    // `Above::hide_in` (the document under the box) needs a built `Above`, which is a `RasterSource` after
    // tools-w28 with no public fields; only the over-the-box half (`show_only`) is asserted here.
    // Over the box, the covering layers alone show.
    let mut over = layers.clone();
    show_only(&mut over, &[tp, inner]);
    let vis = |ls: &[Layer]| [ls[0].visible, ls[1].visible, ls[2].visible];
    assert_eq!(vis(&over), [false, true, true]);
    let inside: Vec<bool> = match &over[1].content {
        LayerContent::Group(g) => g.children.iter().map(|l| l.visible).collect(),
        _ => Vec::new(),
    };
    assert_eq!(inside, [false, false, true]);

    // A layer that blends with what is under it can't be drawn on its own: it stays in the
    // document under the box, and the plain layers around it still cover (#9387).
    layers[2].blend = BlendMode::Multiply;
    assert_eq!(covers(&layers, t), [inner]);
    layers[2].blend = BlendMode::Normal;
    let mut multiply = px("multiply");
    multiply.blend = BlendMode::Multiply;
    let m = multiply.id;
    layers.insert(2, multiply);
    assert_eq!(covers(&layers, t), [tp, inner]);
    assert!(!covers(&layers, t).contains(&m));
    // A group that isn't Normal or Pass Through keeps what is inside it.
    layers[1].blend = BlendMode::Screen;
    layers.remove(2);
    assert_eq!(covers(&layers, t), [tp]);
    assert_eq!(covers(&layers, LayerId::fresh()), [tp, layers[0].id], "not in the stack: every plain layer, the Screen group passed over");
}

/// #9387: an adjustment layer over covering layers is composited with them as well as staying
/// under the box; one with nothing covering under it has nothing to adjust.
#[test]
fn adjustments_over_covering_layers_are_applied_to_them() {
    use photocraft_doc::{Adjustment, Layer};
    let px = |name: &str| Layer::raster(name, photocraft_color::PixelFormat::RGBA8);
    let adjustment = |name: &str| Layer::new(name, LayerContent::Adjustment(Adjustment::Invert));
    let find = |layers: &[Layer], id: LayerId| {
        let (mut out, mut applied) = (Vec::new(), Vec::new());
        covering(layers, id, &mut out, &mut applied);
        (out, applied)
    };
    let (target, under, over, adj_top, adj_between, adj_under) =
        (px("target"), px("under"), px("over"), adjustment("top"), adjustment("between"), adjustment("under"));
    let (t, u, o, top, between, below) = (target.id, under.id, over.id, adj_top.id, adj_between.id, adj_under.id);
    // Bottom to top: target, an adjustment with nothing to adjust over it, two plain layers
    // around another adjustment, and an adjustment on top.
    let layers = vec![target, adj_under, under, adj_between, over, adj_top];
    let (covers, applied) = find(&layers, t);
    assert_eq!(covers, [o, u]);
    assert_eq!(applied, [top, between], "adjustments over a covering layer, top down");
    assert!(!applied.contains(&below), "nothing covers under it");

    // Nothing covers: no adjustment applies.
    let alone = vec![px("a"), adjustment("b")];
    assert_eq!(find(&alone, alone[0].id), (Vec::new(), Vec::new()));
}

/// A context that reports a real GPU's texture limit (the default reports 2048).
fn gpu_ctx() -> egui::Context {
    let ctx = egui::Context::default();
    // Clear the font atlas delta: epaint panics on dropping unapplied deltas in debug builds.
    let mut out = ctx.run_ui(egui::RawInput { max_texture_side: Some(16384), ..Default::default() }, |_| {});
    out.textures_delta.clear();
    ctx
}

#[test]
fn nested_group_preview_excludes_its_siblings() {
    use photocraft_color::PixelFormat;
    use photocraft_doc::Layer;

    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let st = app.session.active_mut().unwrap();
    let doc = Arc::make_mut(st.doc_mut());
    let target_pixels = doc.layers.pop().unwrap();
    let mut sibling = Layer::raster("sibling", PixelFormat::RGBA8);
    sibling.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(12, 12, 20, 20), &[0.0, 0.0, 1.0, 1.0]);
    let target = Layer::group("target", vec![target_pixels]);
    let target_id = target.id;
    doc.layers.push(Layer::group("parent", vec![target, sibling]));

    let (image, _) = preview_image(&st.doc, target_id, None, photocraft_geom::Rect::new(8, 8, 24, 24), 4096, false);
    assert_eq!(image.pixels[8 * image.size[0] + 8], Color32::from_rgb(255, 0, 0), "a sibling in the parent group must not be baked into the moving texture");
}

fn artboard_preview_app(background: photocraft_doc::ArtboardBackground) -> (Box<PhotocraftApp>, LayerId, LayerId) {
    use photocraft_doc::{Artboard, Layer};
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let st = app.session.active_mut().unwrap();
    let doc = Arc::make_mut(st.doc_mut());
    let red = doc.layers.pop().unwrap();
    let red_id = red.id;
    let mut blue = Layer::raster("covering blue", photocraft_color::PixelFormat::RGBA8);
    blue.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(16, 16, 40, 40), &[0.0, 0.0, 1.0, 1.0]);
    let mut board = Layer::group("board", vec![red, blue]);
    let board_id = board.id;
    if let LayerContent::Group(g) = &mut board.content {
        let mut ab = Artboard::new(photocraft_geom::Rect::new(0, 0, 64, 64));
        ab.background = background;
        g.artboard = Some(ab);
    }
    doc.layers = vec![board].into();
    (app, board_id, red_id)
}

#[test]
fn artboard_transform_overlay_does_not_cover_moving_pixels_with_the_board_background() {
    use photocraft_doc::ArtboardBackground;
    for background in [ArtboardBackground::White, ArtboardBackground::Black] {
        let (mut app, board_id, red_id) = artboard_preview_app(background);
        let original = app.session.active().unwrap().doc.clone();
        begin(&mut app, &gpu_ctx()).unwrap();
        let pv = app.transform_preview.as_ref().unwrap();
        let (image, _) = AbovePlan::new(&original, red_id).image(4096).expect("the covering layers' composite");
        // The board's composite spans the whole 64 px board,
        // so the texel of document point (x, y) is at (x, y).
        assert_eq!(image.size, [64, 64], "the composite covers the board");
        let at = |x: usize, y: usize| image.pixels[y * image.size[0] + x];
        assert_eq!(at(12, 12), Color32::TRANSPARENT, "the board background belongs under the moving layer");
        assert_eq!(at(20, 20), Color32::BLUE, "covering siblings must still cover the moving layer");
        let under = photocraft_compose::render(&pv.doc, photocraft_geom::Rect::new(0, 0, 64, 64));
        assert_eq!(under.px[12 * 64 + 12], background.rgba().unwrap(), "the board background remains on the base canvas");
        assert!(!pv.doc.layer(red_id).unwrap().visible);
        cancel(&mut app);
        let LayerContent::Group(g) = &app.session.active().unwrap().doc.layer(board_id).unwrap().content else { panic!("board") };
        assert_eq!(g.artboard.as_ref().unwrap().background, background);
        assert!(Arc::ptr_eq(&app.session.active().unwrap().doc, &original), "preview and cancellation do not edit the document");
    }
}

#[test]
fn artboard_solo_preview_keeps_holes_transparent_and_the_board_clip() {
    use photocraft_doc::ArtboardBackground;
    let (app, board_id, red_id) = artboard_preview_app(ArtboardBackground::White);
    let original = &app.session.active().unwrap().doc;
    let mut solo = (**original).clone();
    solo.layer_mut(red_id).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(-2, -2, 1, 1), &[1.0, 0.0, 0.0, 1.0]);
    solo_layer(&mut solo.layers, red_id);
    let b = photocraft_geom::Rect::new(-2, -2, 66, 66);
    let rendered = photocraft_compose::render(&solo, b);
    let at = |x: i32, y: i32| rendered.px[(y + 2) as usize * 68 + (x + 2) as usize];
    assert_eq!(at(12, 12), [1.0, 0.0, 0.0, 1.0]);
    assert_eq!(at(30, 30), [0.0; 4], "neither the board's white nor another child enters the moving texture");
    assert_eq!(at(-1, -1), [0.0; 4], "the artboard still clips its children");
    let LayerContent::Group(g) = &solo.layer(board_id).unwrap().content else { panic!("board") };
    assert!(g.artboard.is_some(), "keep the board boundary while omitting its background");
}

#[test]
fn artboard_moved_as_a_whole_keeps_its_background() {
    use photocraft_doc::ArtboardBackground;
    let (app, board_id, _) = artboard_preview_app(ArtboardBackground::Black);
    let mut doc = (*app.session.active().unwrap().doc).clone();
    solo_layer(&mut doc.layers, board_id);
    let rendered = photocraft_compose::render(&doc, photocraft_geom::Rect::new(0, 0, 64, 64));
    assert_eq!(rendered.px[50 * 64 + 50], [0.0, 0.0, 0.0, 1.0]);
    show_only(&mut doc.layers, &[board_id]);
    let rendered = photocraft_compose::render(&doc, photocraft_geom::Rect::new(0, 0, 64, 64));
    assert_eq!(rendered.px[50 * 64 + 50], [0.0, 0.0, 0.0, 1.0], "a whole covering artboard keeps its own background");
}

#[test]
fn isolated_transform_keeps_clipped_group_mask_coverage() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    let area = photocraft_geom::Rect::new(2, 4, 16, 15);
    let mut doc = Document::new("", photocraft_geom::Size::new(21, 17), photocraft_doc::ColorMode::Rgb, photocraft_doc::SampleType::U8);
    let mut base = Layer::raster("black", doc.pixel_format());
    base.surface_mut().unwrap().fill_rect(area, &[0.0, 0.0, 0.0, 1.0]);
    let mut ink = Layer::raster("white", doc.pixel_format());
    ink.surface_mut().unwrap().fill_rect(area, &[1.0; 4]);
    let inner = Layer::group("moving", vec![ink]);
    let id = inner.id;
    let mut parent = Layer::group("masked", vec![inner]);
    let (l, t) = (3.5 - 1.0 / 2048.0, 5.5 - 1.0 / 2048.0);
    parent.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(l, t), (14.0, t), (14.0, 13.0), (l, 13.0)])])));
    parent.clipped = true;
    doc.layers.extend([base, parent]);
    let (image, _) = preview_image(&doc, id, None, area, 4096, false);
    let canvas = photocraft_compose::render(&doc, area).to_rgba8();
    for (pixel, rgba) in image.pixels.iter().zip(canvas.pixels.as_chunks::<4>().0) {
        assert_eq!(pixel.a(), rgba[0]);
    }
}

#[test]
fn nested_group_preview_detaches_every_clipped_ancestor() {
    use photocraft_color::PixelFormat;
    use photocraft_doc::Layer;

    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let st = app.session.active_mut().unwrap();
    let doc = Arc::make_mut(st.doc_mut());
    let target_pixels = doc.layers.pop().unwrap();
    let target = Layer::group("target", vec![target_pixels]);
    let target_id = target.id;
    let mut middle = Layer::group("middle clipped ancestor", vec![target]);
    middle.clipped = true;
    let mut inner_base = Layer::raster("hidden inner clipping base", PixelFormat::RGBA8);
    inner_base.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(0, 0, 64, 64), &[0.0, 0.0, 1.0, 1.0]);
    let mut outer = Layer::group("outer clipped ancestor", vec![inner_base, middle]);
    outer.clipped = true;
    doc.layers.push(outer);

    let (image, _) = preview_image(&st.doc, target_id, None, photocraft_geom::Rect::new(8, 8, 24, 24), 4096, false);
    assert_eq!(image.pixels[8 * image.size[0] + 8], Color32::from_rgb(255, 0, 0), "hidden clipping bases must not make a nested target disappear");
}

#[test]
fn several_preview_detaches_clipped_ancestors() {
    use photocraft_color::PixelFormat;
    use photocraft_doc::Layer;
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let st = app.session.active_mut().unwrap();
    let doc = Arc::make_mut(st.doc_mut());
    let first = doc.layers.pop().unwrap();
    let first_id = first.id;
    let mut second = Layer::raster("second", PixelFormat::RGBA8);
    second.surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(32, 8, 48, 24), &[0., 1., 0., 1.]);
    let second_id = second.id;
    let mut group = Layer::group("clipped", vec![first, second]);
    group.clipped = true;
    doc.layers.push(Layer::raster("hidden base", PixelFormat::RGBA8));
    doc.layers.push(group);
    let shown = Several::shown(doc, &[first_id, second_id], &[]);
    let (image, _) = composite_image(&shown, photocraft_geom::Rect::new(0, 0, 64, 64), 4096);
    assert_eq!(image.pixels[16 * image.size[0] + 16], Color32::from_rgb(255, 0, 0));
    assert_eq!(image.pixels[16 * image.size[0] + 40], Color32::from_rgb(0, 255, 0));
}

#[test]
fn unknown_preview_target_keeps_the_previous_document_fallback() {
    let app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let st = app.session.active().unwrap();
    // The canvas's preview document (`pv.doc` after `show_in_canvas`) cannot be reached from a
    // trial without a canvas; the fallback is `preview_image`'s, which `show_in_canvas` reads.
    let (image, _) = preview_image(&st.doc, LayerId::fresh(), None, photocraft_geom::Rect::new(8, 8, 24, 24), 4096, false);
    assert_eq!(image.pixels[8 * image.size[0] + 8], Color32::from_rgb(255, 0, 0));
}

/// The preview reads the layer at full size under the GPU's texture limit and box-filters it by
/// the smallest whole factor above it.
#[test]
fn full_resolution_unless_over_the_texture_limit() {
    let mut s = photocraft_raster::Surface::new(photocraft_color::PixelFormat::RGBA8);
    // A one-pixel checkerboard: any downsampling would turn it grey.
    for y in 0..300 {
        for x in 0..500 {
            if (x + y) % 2 == 0 {
                s.fill_rect(photocraft_geom::Rect::new(x, y, x + 1, y + 1), &[1.0, 1.0, 1.0, 1.0]);
            }
        }
    }
    let r = photocraft_geom::Rect::new(0, 0, 500, 300);
    let full = super::preview::read_surface(&s, r, 8192);
    assert_eq!(full.image.size, [500, 300]);
    assert_eq!(full.base_uv, [1.0, 1.0]);
    for (at, pixel) in full.image.pixels.iter().enumerate() {
        let expected = if (at / 500 + at % 500) % 2 == 0 { Color32::WHITE } else { Color32::TRANSPARENT };
        assert_eq!(*pixel, expected, "full-size texel {at}");
    }

    // Over the limit: every complete 2 x 2 block has two opaque and two transparent pixels.
    let half = Color32::from_rgba_premultiplied(128, 128, 128, 128);
    let small = super::preview::read_surface(&s, r, 256);
    assert_eq!(small.image.size, [250, 150]);
    assert!(small.image.pixels.iter().all(|color| *color == half));
    assert_eq!(small.base_uv, [1.0, 1.0]);

    // An unaligned rectangle crosses the tile boundary and ends with a partial batch and texels.
    let odd = super::preview::read_surface(&s, photocraft_geom::Rect::new(0, 247, 301, 268), 256);
    assert_eq!(odd.image.size, [151, 11]);
    assert!(odd.base_uv[0] < 1.0 && odd.base_uv[1] < 1.0);
    let (corner, rest) = odd.image.pixels.split_last().unwrap();
    assert!(rest.iter().all(|color| *color == half));
    assert_eq!(*corner, Color32::TRANSPARENT);
    // Empty rect: a placeholder, no panic.
    assert_eq!(super::preview::read_surface(&s, photocraft_geom::Rect::new(5, 5, 5, 9), 256).image.size, [1, 1]);
}

#[test]
fn transform_selection_moves_only_the_outline() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 64, "height": 64})).unwrap();
    app.sync_views();
    app.session.execute("select.rect", json!({"x": 8, "y": 8, "width": 16, "height": 16})).unwrap();
    let px0 = app.session.active().unwrap().doc.layers[0].surface().unwrap().read_region(photocraft_geom::Rect::new(0, 0, 64, 64));
    let ctx = app.ctx().clone();
    crate::menus::invoke(&mut app, &ctx, "select.transformSelection", json!({})).unwrap();
    let t = open(&app);
    assert!(t.selection && rect_of(t) == [8.0, 8.0, 24.0, 24.0]);
    assert!(app.transform_preview.as_ref().unwrap().doc.selection.is_none(), "ants hidden while transforming");
    scale_box(&mut app, 2.0, 2.0);
    commit(&mut app);
    let st = app.session.active().unwrap();
    let b = st.doc.selection.as_ref().unwrap().content_bounds();
    assert!(b.width().abs_diff(32) <= 2 && b.x0.abs_diff(0) <= 1, "{b:?}");
    assert_eq!(st.doc.layers[0].surface().unwrap().read_region(photocraft_geom::Rect::new(0, 0, 64, 64)), px0);
}

// ---- Warp ----

/// A 64 px document with a red square over 8..32, in Warp mode on its default grid.
fn warping_square() -> Box<PhotocraftApp> {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 32, 32));
    let app_ctx = app.ctx().clone();
    begin_warp(&mut app, &app_ctx).unwrap();
    app
}

/// A warp anchor dragged with its handles, a split cut through the grid, and the commit.
#[test]
fn warp_mode_drags_anchor_with_handles_splits_and_commits() {
    let mut app = warping_square();
    let ctx = app.ctx().clone();
    assert!(session_warp(&app).warp.is_identity());
    // Drag the bottom-right anchor (point 15) by (+10, +6): its two handles follow.
    let before = warp_mesh(&app);
    let mut dragged = before.clone();
    for k in [15, 14, 11] {
        dragged.points[k] += Vec2::new(10.0, 6.0);
    }
    pull_mesh(&mut app, 1, dragged);
    let m = warp_mesh(&app);
    assert_eq!(m.points[15], Point::new(42.0, 38.0));
    let near = |a: Point, b: Point| (a - b).hypot() < 1e-9;
    assert!(near(m.points[14], Point::new(24.0 + 10.0, 38.0)), "{:?}", m.points[14]);
    assert!(near(m.points[11], Point::new(42.0, 24.0 + 6.0)), "{:?}", m.points[11]);
    split(&mut app, "edit.transform.splitWarpCrosswise", None).unwrap();
    let split_m = warp_mesh(&app);
    assert_eq!(split_m.points.last().copied(), Some(Point::new(42.0, 38.0)), "the corner survives the cut");
    assert!(split_m.us.iter().any(|u| (u - 1.0 / 3.0).abs() < 1e-6) && split_m.us.iter().any(|u| (u - 0.5).abs() < 1e-6));
    commit(&mut app);
    let st = app.session.active().unwrap();
    let b = st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap().content_bounds();
    assert!(b.x1 >= 41 && b.y1 >= 37, "{b:?}");
    assert!(app.ui.transform.is_none());
    // Toggling back to the box drops the warp.
    begin_warp(&mut app, &ctx).unwrap();
    leave_warp(&mut app);
    assert!(open(&app).session.warp().is_none());
}

#[test]
fn a_thin_layer_scaled_then_warped_commits_the_curve() {
    // #5793: a 3 px column stretched wide, switched to Warp and pulled down in the middle.
    // The commit came out straight: the warp's grid was one cell across the 3 source pixels.
    let mut app = app_with_square(128, photocraft_geom::Rect::new(40, 20, 43, 60));
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    scale_box(&mut app, 30.0, 1.0);
    enter_warp(&mut app, &ctx);
    // The bottom edge's two inner points pulled 40 px down: the middle of the edge sags 30 px.
    let mut pulled = warp_mesh(&app);
    for k in [13, 14] {
        pulled.points[k].y += 40.0;
    }
    pull_mesh(&mut app, 1, pulled);
    commit(&mut app);
    assert!(app.ui.transform.is_none(), "{}", app.ui.status);
    let st = app.session.active().unwrap();
    let s = st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap();
    let alpha = |x: i32, y: i32| {
        let mut p = [0.0f32; 4];
        s.read_pixel(x, y, &mut p);
        p[3]
    };
    // The middle sags below the band's old bottom edge (y 60). The pulled edge is a cubic with its inner points 40 px
    // down: across the band (x -3.5 to 86.5) it hangs 120 t (1 - t) px, 30 in the middle and about 20 at x 15, so y 82
    // is inside the band in the middle and below it at x 15. The band is opaque only between its outer source pixels'
    // centres (x 11.5 to 71.5): the 30× stretch spreads each edge pixel over 30 px.
    assert!(alpha(41, 70) > 0.99 && alpha(41, 82) > 0.99, "middle {} {}", alpha(41, 70), alpha(41, 82));
    assert!(alpha(15, 82) < 0.01 && alpha(15, 40) > 0.99, "side {} {}", alpha(15, 82), alpha(15, 40));
}

/// #7885: a surface drag (a press inside a cell, on no anchor or handle) commits exactly as
/// the preview draws it. The layer is a gradient whose colour encodes where each pixel came
/// from, so every committed pixel says which source point landed there; the preview puts
/// source point `p` at `warp.map(p)`, and the commit must agree.
#[test]
fn warp_surface_drag_commits_as_previewed() {
    const N: i32 = 96;
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": N, "height": N})).unwrap();
    app.sync_views();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    let code = |x: f64, y: f64| [x / (N - 1) as f64, y / (N - 1) as f64];
    app.session
        .edit("paint", |doc, a| {
            let s = doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap();
            for y in 0..N {
                for x in 0..N {
                    let [r, g] = code(x as f64, y as f64);
                    s.write_pixel(x, y, &[r as f32, g as f32, 0.5, 1.0]);
                }
            }
            Ok(())
        })
        .unwrap();
    let app_ctx = app.ctx().clone();
    begin_warp(&mut app, &app_ctx).unwrap();
    // A pull of the surface inside the top-left cell: the grid's four inner points move.
    let (start, by) = ([30.0, 30.0], Vec2::new(9.0, -5.0));
    let mut pulled = warp_mesh(&app);
    for k in [5, 6, 9, 10] {
        pulled.points[k] += by;
    }
    pull_mesh(&mut app, 1, pulled);
    // What the preview draws: the mapping of the warp the session holds.
    let previewed = session_warp(&app).warp.clone();
    let landed = previewed.map(start[0], start[1]);
    assert!((landed.0 - start[0]).abs() > 1.0 || (landed.1 - start[1]).abs() > 1.0, "the pulled surface moved: {landed:?}");
    commit(&mut app);
    assert!(app.ui.transform.is_none(), "{}", app.ui.status);
    let st = app.session.active().unwrap();
    let s = st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap();
    let from = |x: f64, y: f64| {
        let mut p = [0.0f32; 4];
        s.read_pixel(x.round() as i32, y.round() as i32, &mut p);
        [p[0] as f64 * (N - 1) as f64, p[1] as f64 * (N - 1) as f64]
    };
    // The grabbed point's pixel moved with the pull: the edit did not get lost.
    let got = from(landed.0, landed.1);
    assert!((got[0] - start[0]).abs() < 2.0 && (got[1] - start[1]).abs() < 2.0, "pixel at the landing point came from {got:?}, not {start:?}");
    // And everywhere else the committed pixels sit where the preview put them.
    for j in 1..12 {
        for i in 1..12 {
            let src = [i as f64 * 8.0, j as f64 * 8.0];
            let (dx, dy) = previewed.map(src[0], src[1]);
            if !(1.0..(N - 2) as f64).contains(&dx) || !(1.0..(N - 2) as f64).contains(&dy) {
                continue;
            }
            let got = from(dx, dy);
            assert!((got[0] - src[0]).abs() < 2.0 && (got[1] - src[1]).abs() < 2.0, "{src:?} previewed at {:?} but committed {got:?} there", (dx, dy));
        }
    }
}

/// An armed Split button places one split line, then the mode ends (#12498). The grid reports
/// the split as a `Set` of the cut mesh.
#[test]
fn an_armed_split_places_one_line_and_disarms() {
    let mut app = app_with_square(512, photocraft_geom::Rect::new(56, 56, 456, 356));
    let app_ctx = app.ctx().clone();
    begin_warp(&mut app, &app_ctx).unwrap();
    app.transform_preview.as_mut().unwrap().split = Some(WarpSplit::Vertical);
    let before = warp_mesh(&app);
    let cut = before.split(WarpSplit::Vertical, 0, 0, 0.5, 0.5);
    let mut events = EditEvents::new();
    events.push(EditEvent::set(Mixed::Same(before.clone()), cut, "Split warp".into(), None));
    grid_edit(&mut app, &events, true);
    assert_eq!(warp_mesh(&app).us.len(), before.us.len() + 1, "one column of anchors at the cut");
    assert_eq!(warp_mesh(&app).vs, before.vs, "no row");
    assert!(app.transform_preview.as_ref().unwrap().split.is_none(), "the mode ends after one split");
}

/// A preset warp becomes a custom one only when an edit reaches the grid; a pass with no edit
/// leaves it alone (no invisible undo step).
#[test]
fn a_press_on_a_preset_warp_converts_it_only_when_it_grabs_the_grid() {
    let mut app = warping_square();
    let preset = Warp::preset(WarpStyle::Arc, 50.0, rect_of(open(&app)));
    set_warp(&mut app, preset.clone());
    // A press that misses the grid reports no edit.
    grid_edit(&mut app, &EditEvents::new(), false);
    assert_eq!(session_warp(&app).warp, preset, "no edit changes nothing");
    // An edit of the grid: the preset becomes a custom mesh.
    let mut tugged = warp_mesh(&app);
    tugged.points[5] += Vec2::new(3.0, 2.0);
    pull_mesh(&mut app, 1, tugged);
    assert_eq!(session_warp(&app).warp.style, WarpStyle::Custom);
}

// ---- Layer masks (#205) ----

/// `app_with_square` (red over 8..24) plus a reveal-all mask hiding x < 16.
fn masked_app(linked: bool) -> Box<PhotocraftApp> {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.session.execute("layer.layerMask.revealAll", json!({})).unwrap();
    app.session
        .edit("mask", |doc, a| {
            let m = doc.layer_mut(a.unwrap()).unwrap().mask.as_mut().unwrap();
            m.surface.fill_rect(photocraft_geom::Rect::new(0, 0, 16, 64), &[0.0]);
            m.linked = linked;
            Ok(())
        })
        .unwrap();
    app
}

fn texel_alpha(img: &egui::ColorImage, x: usize, y: usize) -> u8 {
    img.pixels[y * img.size[0] + x].a()
}

/// The moving pixels, converted for the monitor the way the canvas display converts them.
fn shown_texels(app: &PhotocraftApp) -> egui::ColorImage {
    let raw = app.transform_preview.as_ref().unwrap().textures.level_image(0).expect("the moving pixels").0;
    match super::draw::preview_display(app, app.ctx()) {
        Some(display) => (display.convert)(&raw),
        None => (*raw).clone(),
    }
}

#[test]
fn transform_preview_preserves_displayed_profile_colors() {
    let bounds = photocraft_geom::Rect::new(0, 0, 8, 8);
    for (wide_gamut, monitor, warp) in [(false, "srgb", false), (true, "srgb", false), (false, "display-p3", false), (true, "srgb", true)] {
        let mut app = app_with_square(8, bounds);
        app.session
            .edit("original color sample", |doc, active| {
                if wide_gamut {
                    doc.icc_profile = Some(craft::cms::Builtin::AdobeRgbCompat.profile().to_bytes());
                }
                doc.layer_mut(active.unwrap()).unwrap().surface_mut().unwrap().fill_rect(bounds, &[0.55, 0.35, 0.2, 1.0]);
                Ok(())
            })
            .unwrap();
        app.session.color_mut().settings.monitor_profile = monitor.into();
        let st = app.session.active().unwrap();
        let display = app.session.color().canvas_display(&st.doc).unwrap();
        assert_eq!(!display.is_identity(), wide_gamut || monitor != "srgb");
        let composite = photocraft_compose::render(&st.doc, bounds);
        let expected = crate::canvas::display_image(Some(&display), &composite);
        let ctx = gpu_ctx();
        if warp {
            begin_warp(&mut app, &ctx).unwrap();
        } else {
            begin(&mut app, &ctx).unwrap();
        }
        let shown = shown_texels(&app);
        assert_eq!(shown.pixels[0], expected.pixels[0], "transform changed displayed color; wide_gamut={wide_gamut}, monitor={monitor}, warp={warp}");
    }
}

#[test]
fn preview_applies_the_linked_mask() {
    for linked in [true, false] {
        let app = masked_app(linked);
        let st = app.session.active().unwrap();
        let id = st.active_layer.unwrap();
        let b = photocraft_geom::Rect::new(8, 8, 24, 24);
        let (img, _) = preview_image(&st.doc, id, None, b, 4096, false);
        // Texel x = doc x − 8: x 10 is hidden by the mask, x 20 shows.
        assert_eq!(texel_alpha(&img, 12, 4), 255);
        assert_eq!(texel_alpha(&img, 2, 4), if linked { 0 } else { 255 }, "linked={linked}");
    }
    // With a selection the lifted pixels carry the mask too.
    let mut app = masked_app(true);
    app.session.execute("select.rect", json!({"x": 8, "y": 8, "width": 12, "height": 16})).unwrap();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let st = app.session.active().unwrap();
    let sel = st.doc.selection.clone().unwrap();
    let id = st.active_layer.unwrap();
    let (lifted, _) = photocraft_engine::transform_cmds::split_selected(st.doc.layer(id).unwrap().surface().unwrap(), &sel).unwrap();
    let b = photocraft_geom::Rect::new(8, 8, 20, 24);
    let (img, _) = preview_image(&st.doc, id, Some(&lifted), b, 4096, false);
    assert_eq!(texel_alpha(&img, 2, 4), 0, "masked");
    assert_eq!(texel_alpha(&img, 10, 4), 255, "revealed");
}

/// The Transform Selection preview is the blue tint over the selection, not the document's own
/// (red) pixels under a monitor profile.
#[test]
fn transform_selection_tint_is_not_document_color() {
    let mut app = app_with_square(8, photocraft_geom::Rect::new(0, 0, 8, 8));
    app.session.color_mut().settings.monitor_profile = "display-p3".into();
    app.session.execute("select.rect", json!({"x": 0, "y": 0, "width": 8, "height": 8})).unwrap();
    let ctx = gpu_ctx();
    begin_selection(&mut app, &ctx).unwrap();
    let (raw, _) = app.transform_preview.as_ref().unwrap().textures.level_image(0).unwrap();
    assert!(raw.pixels.iter().any(|p| p.a() > 0), "the selection has a tint");
    for p in raw.pixels.iter().filter(|p| p.a() > 0) {
        assert!(p.b() > p.r() && p.b() > p.g(), "the tint is blue, not the document's red: {p:?}");
    }
}

#[test]
fn transform_covering_layer_uses_the_same_monitor_profile() {
    let bounds = photocraft_geom::Rect::new(0, 0, 8, 8);
    let mut app = app_with_square(8, bounds);
    let lower = app.session.active().unwrap().active_layer.unwrap();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    let upper = app.session.active().unwrap().active_layer.unwrap();
    app.session
        .edit("original color samples", |doc, _| {
            doc.layer_mut(lower).unwrap().surface_mut().unwrap().fill_rect(bounds, &[0.55, 0.35, 0.2, 1.0]);
            doc.layer_mut(upper).unwrap().surface_mut().unwrap().fill_rect(bounds, &[0.2, 0.5, 0.7, 1.0]);
            Ok(())
        })
        .unwrap();
    app.session.color_mut().settings.monitor_profile = "display-p3".into();
    let doc = app.session.active().unwrap().doc.clone();
    let display = app.session.color().canvas_display(&doc).unwrap();
    let expected = [lower, upper].map(|id| {
        let mut solo = (*doc).clone();
        for layer in &mut solo.layers {
            layer.visible = layer.id == id;
        }
        crate::canvas::display_image(Some(&display), &photocraft_compose::render(&solo, bounds)).pixels[0]
    });
    app.session.execute("layer.select", json!({"layer": lower.0})).unwrap();
    let ctx = gpu_ctx();
    begin(&mut app, &ctx).unwrap();
    // The moving pixels and the covering layers' composite go through one display conversion.
    let moving = shown_texels(&app).pixels[0];
    let (covering_raw, _) = AbovePlan::new(&doc, lower).image(4096).expect("the upper layer covers");
    let covering = match super::draw::preview_display(&app, app.ctx()) {
        Some(display) => (display.convert)(&covering_raw),
        None => covering_raw,
    }
    .pixels[0];
    assert_eq!([moving, covering], expected, "moving pixels and covering pixels use the same display conversion");
}

#[test]
fn preview_feathers_the_linked_mask() {
    // A feathered pixel mask without a vector mask: the compositor softens the edge at x 16,
    // so the moving texels must be soft there too, not hard until the commit (#4560).
    let mut app = masked_app(true);
    app.session
        .edit("feather", |doc, a| {
            doc.layer_mut(a.unwrap()).unwrap().mask.as_mut().unwrap().feather = 4.0;
            Ok(())
        })
        .unwrap();
    let st = app.session.active().unwrap();
    let id = st.active_layer.unwrap();
    let b = photocraft_geom::Rect::new(8, 8, 24, 24);
    let (img, _) = preview_image(&st.doc, id, None, b, 4096, false);
    // Texel x 7 = doc x 15, just inside the hidden half; texel x 8 = doc x 16, just revealed.
    assert!(texel_alpha(&img, 7, 4) > 0, "the feather reaches into the hidden side");
    assert!(texel_alpha(&img, 8, 4) < 255, "the feather reaches into the revealed side");
    // The same values the compositor masks the committed layer with.
    let m = photocraft_compose::masks::combined_mask(st.doc.layer(id).unwrap(), b).unwrap();
    for x in [6usize, 7, 8, 9, 15] {
        let want = (m.sample_channel(8 + x as i32, 12, 0) * 255.0).round() as i32;
        assert!((i32::from(texel_alpha(&img, x, 4)) - want).abs() <= 1, "texel {x}");
    }
}

/// #5239: a smart object clipped to the layer under it previewed as nothing while the box
/// was open (its flattened render hid the clipping base too).
#[test]
fn preview_of_a_clipped_smart_object_is_not_empty() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.session.execute("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint", |doc, a| {
            doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(0, 0, 64, 64), &[0.0, 0.0, 1.0, 1.0]);
            Ok(())
        })
        .unwrap();
    app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.session.execute("layer.createClippingMask", json!({})).unwrap();
    let st = app.session.active().unwrap();
    let id = st.active_layer.unwrap();
    assert!(st.doc.layer(id).unwrap().clipped);
    let (img, _) = preview_image(&st.doc, id, None, photocraft_geom::Rect::new(0, 0, 64, 64), 4096, false);
    assert_eq!(texel_alpha(&img, 32, 32), 255, "the moving object shows");
}

#[test]
fn targeted_unlinked_mask_transforms_alone_through_the_box() {
    let mut app = masked_app(false);
    app.ui.mask_target = true;
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let t = open(&app);
    assert_eq!(t.target, Some(json!("mask")));
    assert_eq!(rect_of(t), [0.0, 0.0, 16.0, 64.0], "the box frames the mask's content");
    // The preview document shows the mask vacated (revealed).
    let pd = &app.transform_preview.as_ref().unwrap().doc;
    assert!(pd.layer(app.session.active().unwrap().active_layer.unwrap()).unwrap().mask.as_ref().unwrap().surface.sample_channel(4, 4, 0) > 0.99);
    // Move the box 20 px right and commit.
    move_box(&mut app, 20.0, 0.0);
    commit(&mut app);
    assert!(!app.ui.status_error, "{}", app.ui.status);
    let st = app.session.active().unwrap();
    let l = st.doc.layer(st.active_layer.unwrap()).unwrap();
    let m = &l.mask.as_ref().unwrap().surface;
    assert!(m.sample_channel(4, 30, 0) > 0.99 && m.sample_channel(30, 30, 0) < 0.01, "mask moved 20 px right");
    assert_eq!(l.surface().unwrap().content_bounds(), photocraft_geom::Rect::new(8, 8, 24, 24), "pixels untouched");
    // Warp mode doesn't apply to a lone mask.
    app.ui.mask_target = true;
    begin(&mut app, &ctx).unwrap();
    let app_ctx = app.ctx().clone();
    enter_warp(&mut app, &app_ctx);
    assert!(open(&app).session.warp().is_none());
}

#[test]
fn mask_view_keeps_move_and_transform_available_behind_a_colour_set() {
    for view in ["gray", "overlay"] {
        let mut app = masked_app(false);
        app.run("channel.target", json!({"colors":[0,2]})).unwrap();
        app.run("view.layerMask", json!({"mode":view})).unwrap();
        assert!(crate::menus::is_enabled(&app, "edit.freeTransform"));
        let st = app.session.active().unwrap();
        let layer = st.active_layer.unwrap();
        let original = st.doc.layer(layer).unwrap().surface().unwrap().clone();
        let app_ctx = app.ctx().clone();
        begin(&mut app, &app_ctx).unwrap();
        assert_eq!(open(&app).target, Some(json!("mask")));
        move_box(&mut app, 20.0, 0.0);
        commit(&mut app);
        assert!(!app.ui.status_error, "{}", app.ui.status);
        app.ui.tool = crate::state::Tool::Move;
        app.ui.tool_options.move_auto_select = false;
        app.ui.extras.snap = false;
        app.ui.view.show.smart_guides = false;
        let mods = egui::Modifiers::NONE;
        crate::canvas::tool_event(&mut app, crate::canvas::ToolEvent::Down { x: 28.0, y: 30.0, pressure: 1.0 }, mods);
        crate::canvas::tool_event(&mut app, crate::canvas::ToolEvent::Move { x: 38.0, y: 30.0, pressure: 1.0 }, mods);
        crate::canvas::tool_event(&mut app, crate::canvas::ToolEvent::Up { x: 38.0, y: 30.0 }, mods);
        assert!(!app.ui.status_error, "{}", app.ui.status);
        let actual = app.session.active().unwrap().doc.layer(layer).unwrap();
        assert_eq!(actual.surface().unwrap(), &original);
        let mask = &actual.mask.as_ref().unwrap().surface;
        assert!(mask.sample_channel(24, 30, 0) > 0.99 && mask.sample_channel(40, 30, 0) < 0.01, "only the mask moved");
    }
}

/// Batch 16 review: ⌥⌘T with the unlinked mask of a linked layer targeted still copies; only the
/// layer's own pixels take the link group's box without a copy.
#[test]
fn free_transform_a_copy_of_a_targeted_mask_on_a_linked_layer_still_copies() {
    let mut app = masked_app(false);
    let a = app.session.active().unwrap().active_layer.unwrap();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    let b = app.session.active().unwrap().active_layer.unwrap();
    app.session.execute("layer.select", json!({"layer": a.0})).unwrap();
    app.session.execute("layer.select", json!({"layer": b.0, "mode": "add"})).unwrap();
    assert_eq!(app.session.execute("layer.linkLayers", json!({})).unwrap()["linked"], true);
    app.session.execute("layer.select", json!({"layer": a.0})).unwrap();
    app.ui.mask_target = true;
    let layers = app.session.active().unwrap().doc.layers.len();
    let app_ctx = app.ctx().clone();
    crate::menus::invoke(&mut app, &app_ctx, "edit.freeTransformCopy", json!({})).unwrap();
    assert_eq!(app.session.active().unwrap().doc.layers.len(), layers + 1, "the layer is copied");
    assert_eq!(open(&app).made, Some(MadeLayer::Copy));
    cancel(&mut app);
}

#[test]
fn linked_mask_target_transforms_the_layer() {
    let mut app = masked_app(true);
    app.ui.mask_target = true;
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    assert_eq!(open(&app).target, None);
    assert_eq!(rect_of(open(&app)), [8.0, 8.0, 24.0, 24.0]);
}

/// ⌘T with Path Selection and a path transforms the path, not the layer's pixels, as one
/// undoable step; it works on the Background too.
#[test]
fn free_transform_moves_the_selected_path_not_pixels() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    let ctx = app.ctx().clone();
    app.session.execute("file.new", json!({"width": 64, "height": 64})).unwrap();
    app.sync_views();
    app.run("path.set", json!({"name": "work", "path": {"subpaths": [{"closed": true, "knots": [[10, 10], [30, 10], [30, 20], [10, 20]]}]}})).unwrap();
    app.ui.tool = Tool::PathSelection;
    assert!(crate::menus::is_enabled(&app, "edit.freeTransform"), "a path is transformable on the Background");
    let pixels = app.session.active().unwrap().doc.layers[0].surface().cloned();
    let steps = app.session.active().unwrap().history.past_len();
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    let t = open(&app);
    assert_eq!(rect_of(t), [10.0, 10.0, 30.0, 20.0], "the box frames the path");
    assert_eq!(t.path, Some(json!({"name": "work"})));
    // Twice as wide and 5 px down.
    set_quad(&mut app, [[10.0, 15.0], [50.0, 15.0], [50.0, 25.0], [10.0, 25.0]]);
    commit(&mut app);
    let st = app.session.active().unwrap();
    assert_eq!(st.history.past_len(), steps + 1, "one step");
    let wp = st.doc.work_path.as_ref().unwrap();
    let anchors: Vec<[f64; 2]> = wp.subpaths[0].knots.iter().map(|k| [k.anchor.x, k.anchor.y]).collect();
    assert_eq!(anchors, vec![[10.0, 15.0], [50.0, 15.0], [50.0, 25.0], [10.0, 25.0]]);
    assert_eq!(st.doc.layers[0].surface().cloned(), pixels, "the pixels stay put");

    // ⌘-drag of a corner (Distort) maps the path onto the box (#3027): one step.
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    app.ui.transform.as_mut().unwrap().edit_box(|b| b.quad[2] = Point::new(70.0, 40.0));
    commit(&mut app);
    let st = app.session.active().unwrap();
    assert_eq!(st.history.past_len(), steps + 2, "one step: {}", app.ui.status);
    let anchors: Vec<[f64; 2]> = st.doc.work_path.as_ref().unwrap().subpaths[0].knots.iter().map(|k| [k.anchor.x, k.anchor.y]).collect();
    let want = [[10.0, 15.0], [50.0, 15.0], [70.0, 40.0], [10.0, 25.0]];
    assert!(anchors.iter().zip(want).all(|(a, b)| (a[0] - b[0]).abs() < 1e-9 && (a[1] - b[1]).abs() < 1e-9), "{anchors:?}");

    // Edit › Transform Path › Warp bends it: one more step.
    crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
    assert!(open(&app).session.warp().is_some(), "Warp mode on a path");
    let bounds = rect_of(open(&app));
    set_warp(&mut app, Warp { style: WarpStyle::Arc, bend: 50.0, ..Warp::none(bounds) });
    commit(&mut app);
    let st = app.session.active().unwrap();
    assert_eq!(st.history.past_len(), steps + 3, "one step: {}", app.ui.status);
    assert!(st.doc.work_path.as_ref().unwrap().subpaths[0].knots.len() > 4, "the warp bends the edges");

    // Without a path tool, ⌘T is the pixel transform again.
    app.ui.tool = Tool::Move;
    app.run("layer.new.layer", json!({})).unwrap();
    assert!(crate::vector_ui::free_transform_path(&app).is_none());
}

#[test]
fn warp_on_edited_type_discards_the_old_deferred_preview() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.run("file.new", json!({"width": 200, "height": 100})).unwrap();
    app.sync_views();
    app.run("type.create", json!({"x": 10, "y": 60, "text": "Hello"})).unwrap();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    defer_failing_preview(&mut app, &ctx);
    let layer = LayerId(open(&app).layer);
    let before = frame_of(&app, layer).unwrap();
    move_box(&mut app, 12.0, 0.0);

    crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();

    assert_eq!(frame_of(&app, layer), Some(before.translate(12, 0)), "Warp applies the edit first");
    assert!(session_warp(&app).on_type, "Warp opens on the moved editable type");
    assert!(preview_ready(&app), "Warp has a prepared preview of the moved layer");
}

/// Edit › Transform › Warp on editable type (#3004), as in Photoshop: no rasterize prompt, no
/// mesh to drag, only the warp styles; the commit is the type's own Warp Text, one step, and
/// the layer stays type.
#[test]
fn warp_on_type_takes_a_style_and_keeps_the_type_editable() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 200, "height": 100})).unwrap();
    app.sync_views();
    app.run("type.create", json!({"x": 10, "y": 60, "text": "Hello"})).unwrap();
    let ctx = app.ctx().clone();
    let past = |app: &PhotocraftApp| app.session.active().unwrap().history.past_len();
    let before = past(&app);
    crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
    assert!(!app.dialog_open(), "no prompt");
    let w0 = session_warp(&app).warp.clone();
    assert!(session_warp(&app).on_type, "type takes only the styles");
    // Unwarped type opens as Arc at Bend 0 (#12499).
    assert_eq!((w0.style, w0.bend), (WarpStyle::Arc, 0.0));
    // No grid to cut on type.
    assert!(split(&mut app, "edit.transform.splitWarpCrosswise", None).is_err());
    assert_eq!(session_warp(&app).warp, w0, "the refused split changed nothing");
    // Pick Flag in the options bar, then Enter.
    set_warp(&mut app, Warp { style: WarpStyle::Flag, bend: 40.0, ..Warp::none(w0.bounds) });
    commit(&mut app);
    assert!(!app.ui.status_error, "{}", app.ui.status);
    let st = app.session.active().unwrap();
    let LayerContent::Text(t) = &st.doc.layer(st.active_layer.unwrap()).unwrap().content else { panic!("still type") };
    let tw = t.warp.as_ref().expect("Warp Text set");
    assert_eq!((tw.style.as_str(), tw.value, tw.horizontal), ("warpFlag", 40.0, true));
    assert_eq!(past(&app), before + 1, "one history step");
    // Warp again shows Flag; None takes it off in one more step.
    begin_warp(&mut app, &ctx).unwrap();
    assert_eq!(session_warp(&app).warp.style, WarpStyle::Flag);
    let bounds = rect_of(open(&app));
    set_warp(&mut app, Warp::none(bounds));
    commit(&mut app);
    let st = app.session.active().unwrap();
    assert!(matches!(&st.doc.layer(st.active_layer.unwrap()).unwrap().content, LayerContent::Text(t) if t.warp.is_none()));
    assert_eq!(past(&app), before + 2);
}

// ---- Cylinder (#4112) ----

/// The cylinder a Warp starts with, as the framework's `CylinderValues::for_box` gives it.
fn cylinder_start(bounds: [f64; 4]) -> Warp {
    Warp::cylinder(&CylinderValues::for_box(bounds).to_array(), bounds).expect("a cylinder over the box")
}

/// In Warp mode a cylinder's handle drags set its values and the preview follows; Undo steps back
/// through the drags; Enter commits the cylinder, which a smart object keeps as one with the
/// dragged values, and Warp mode shows it again as a cylinder, whose untouched commit is no step.
#[test]
fn warp_mode_drags_a_cylinders_handles_and_commits_it_as_a_cylinder() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 32, 32));
    let ctx = app.ctx().clone();
    app.run("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    begin_warp(&mut app, &ctx).unwrap();
    let b = rect_of(open(&app));
    set_warp(&mut app, cylinder_start(b));
    settle(&mut app);
    let v0 = cylinder_of(&app);
    // The bend handle, dragged 3 px down (a quarter of the 12 px half axis): both arcs bend more.
    let mut bent = v0;
    (bent[4], bent[5]) = (v0[4] + 0.25, v0[5] + 0.25);
    drag_cylinder(&mut app, 1, bent);
    let v = cylinder_of(&app);
    assert!((v[4] - (v0[4] + 0.25)).abs() < 1e-9 && (v[5] - (v0[5] + 0.25)).abs() < 1e-9, "{v:?}");
    // The preview is the mesh of the new values, and the warp is still a cylinder.
    let w = session_warp(&app).warp.clone();
    assert_eq!(w.style, WarpStyle::Cylinder);
    assert_eq!(w.mesh, Warp::cylinder(&v, b).unwrap().mesh);
    assert!(w.mesh != Warp::cylinder(&v0, b).unwrap().mesh);
    settle(&mut app);
    // The wrap handle, dragged 3 px right: a quarter of the 12 px half axis further along.
    let mut wrapped = cylinder_of(&app);
    wrapped[6] = v0[6] - 0.25;
    drag_cylinder(&mut app, 2, wrapped);
    assert!((cylinder_of(&app)[6] - wrapped[6]).abs() < 1e-9, "{:?}", cylinder_of(&app));
    settle(&mut app);
    // A drag on the surface moves the whole cylinder.
    let before = cylinder_of(&app);
    let mut moved = before;
    (moved[0], moved[2], moved[1], moved[3]) = (before[0] + 4.0, before[2] + 4.0, before[1] + 2.0, before[3] + 2.0);
    drag_cylinder(&mut app, 3, moved);
    let moved = cylinder_of(&app);
    assert_eq!([moved[0] - before[0], moved[2] - before[2], moved[1] - before[1], moved[3] - before[3]], [4.0, 4.0, 2.0, 2.0], "{moved:?}");
    assert_eq!(&moved[4..], &before[4..], "the shape is unchanged");
    settle(&mut app);
    // Undo and Redo step through the drags inside the session.
    let _ = intercept(&mut app, "edit.undo", &json!({}));
    assert_eq!(cylinder_of(&app), before, "undo takes back the move");
    let _ = intercept(&mut app, "edit.undo", &json!({}));
    assert!((cylinder_of(&app)[6] - v0[6]).abs() < 1e-9, "undo takes back the wrap: {:?}", cylinder_of(&app));
    let _ = intercept(&mut app, "edit.redo", &json!({}));
    assert!((cylinder_of(&app)[6] - wrapped[6]).abs() < 1e-9, "redo: {:?}", cylinder_of(&app));
    let v = cylinder_of(&app);
    let steps = app.session.active().unwrap().history.past_len();
    commit(&mut app);
    assert!(app.ui.transform.is_none(), "{}", app.ui.status);
    let st = app.session.active().unwrap();
    assert_eq!(st.history.past_len(), steps + 1, "one step");
    let photocraft_doc::LayerContent::Smart(sm) = &st.doc.layer(st.active_layer.unwrap()).unwrap().content else { panic!("smart") };
    assert_eq!(sm.warp.as_ref().map(|w| w.style), Some(WarpStyle::Cylinder), "the smart object keeps a cylinder");
    // Warp mode shows the same cylinder again, with its values, and Enter changes nothing.
    begin_warp(&mut app, &ctx).unwrap();
    assert_eq!(session_warp(&app).warp.style, WarpStyle::Cylinder);
    for (a, b) in cylinder_of(&app).iter().zip(&v) {
        assert!((a - b).abs() < 1e-6, "{:?} vs {v:?}", cylinder_of(&app));
    }
    let steps = app.session.active().unwrap().history.past_len();
    commit(&mut app);
    assert!(app.ui.transform.is_none(), "{}", app.ui.status);
    assert_eq!(app.session.active().unwrap().history.past_len(), steps, "untouched: no step");
}

/// Warp mode on a smart object that already has a warp previews the source placed without it,
/// over the warp box, so the mesh warps the picture once and it sits on the grid (#9798). The
/// texels read when the box opened were the warped render, taller than the box by the lower
/// arc's bulge; warping them again put the picture well inside the lines.
#[test]
fn warp_mode_previews_a_stored_smart_warp_from_the_unwarped_source() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 32, 32));
    let ctx = app.ctx().clone();
    app.run("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.run("layer.smartObjects.warp", json!({"style": "cylinder", "values": [8, 32, 32, 8, 0.5, 0.5, 0.85], "rect": [8, 8, 32, 32]})).unwrap();
    // The warped render reaches below the box.
    let st = app.session.active().unwrap();
    let warped = st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap().content_bounds();
    assert!(warped.y1 > 36, "{warped:?}");
    begin_warp(&mut app, &ctx).unwrap();
    let t = open(&app);
    assert_eq!(rect_of(t), [8.0, 8.0, 32.0, 32.0]);
    assert_eq!(t.session.warp().map(|w| w.warp.style), Some(WarpStyle::Cylinder));
    let (img, _) = app.transform_preview.as_ref().unwrap().textures.level_image(0).unwrap();
    assert_eq!(img.size, [24, 24], "the texels cover the box, not the warped render");
    // Opaque to its corners: the flat square, not the cylinder's shape (whose corners are clear).
    for (x, y) in [(0, 0), (23, 0), (0, 23), (23, 23), (12, 12)] {
        assert_eq!(img.pixels[y * 24 + x].a(), 255, "texel {x},{y}");
    }
}

#[test]
fn a_stored_warp_keeps_both_sources_when_parent_strength_changes() {
    use photocraft_doc::{Layer, Path, Subpath, VectorMask};
    fn image(app: &PhotocraftApp) -> Arc<egui::ColorImage> {
        app.transform_preview.as_ref().unwrap().textures.level_image(0).unwrap().0
    }
    let sample = |app: &PhotocraftApp| {
        let img = image(app);
        let [w, h] = img.size;
        let alpha = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w / 2, h / 2)].map(|(x, y)| img.pixels[y * w + x].a());
        (img.size, alpha)
    };
    for prop in ["opacity", "fill"] {
        let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 32, 32));
        app.run("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
        app.run("layer.smartObjects.warp", json!({"style": "cylinder", "values": [8, 32, 32, 8, 0.5, 0.5, 0.85], "rect": [8, 8, 32, 32]})).unwrap();
        let id = app.session.active().unwrap().active_layer.unwrap();
        app.session
            .edit("nest the cylinder", |doc, _| {
                let smart = doc.layers.pop().unwrap();
                assert_eq!(smart.id, id);
                let mut inner = Layer::group("inner", vec![smart]);
                inner.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(0.0, 0.0), (64.0, 0.0), (64.0, 64.0), (0.0, 64.0)])])));
                doc.layers.push(Layer::group("outer", vec![inner]));
                Ok(())
            })
            .unwrap();
        let parent = app.session.active().unwrap().doc.layers.last().unwrap().id;
        let ctx = app.ctx().clone();
        begin_warp(&mut app, &ctx).unwrap();
        let session = open(&app).id;
        let warp = session_warp(&app).clone();
        assert_eq!(warp.warp.style, WarpStyle::Cylinder);
        // Also edit in box mode with the flat source parked for re-entry.
        for (in_warp, strength) in [(true, 1.0), (true, 0.5), (true, 1.0), (false, 0.5)] {
            if !in_warp {
                leave_warp(&mut app);
                settle(&mut app);
            }
            app.run("layer.setProps", json!({"layer": parent.0, (prop): strength})).unwrap();
            follow_edits(&mut app);
            let state = app.session.active().unwrap();
            assert_eq!(state.active_layer, Some(id));
            let outer = state.doc.layer(parent).unwrap();
            assert_eq!((outer.opacity, outer.fill_opacity), if prop == "opacity" { (strength, 1.0) } else { (1.0, strength) });
            let mut fresh = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
            fresh.session.add_document((*state.doc).clone(), None);
            fresh.sync_views();
            fresh.run("layer.select", json!({"layer": id.0})).unwrap();
            let fresh_ctx = fresh.ctx().clone();
            begin(&mut fresh, &fresh_ctx).unwrap();
            let check = |app: &PhotocraftApp, fresh: &PhotocraftApp| {
                assert_eq!(open(app).id, session);
                assert_eq!(rect_of(open(app)), rect_of(open(fresh)));
                assert_eq!(quad_of(open(app)), quad_of(open(fresh)));
                assert_eq!(open(app).session.warp(), open(fresh).session.warp());
                assert_eq!(sample(app), sample(fresh), "{prop}={strength}, frame {:?}", rect_of(open(app)));
                assert!(image(app).pixels == image(fresh).pixels);
            };
            if in_warp {
                enter_warp(&mut fresh, &fresh_ctx);
                check(&app, &fresh);
                leave_warp(&mut app);
                leave_warp(&mut fresh);
                settle(&mut app);
            }
            check(&app, &fresh);
            enter_warp(&mut app, &ctx);
            enter_warp(&mut fresh, &fresh_ctx);
            settle(&mut app);
            assert_eq!(session_warp(&app), &warp);
            assert_eq!(sample(&fresh), ([24, 24], [(strength * 255.0).round() as u8; 5]));
            check(&app, &fresh);
        }
    }
}

/// Leaving Warp mode, and Undo back into Free Transform, show the render with the stored warp
/// again (the texels the box opened with), and re-entering shows the source without it (#9798).
#[test]
fn leaving_warp_mode_restores_the_stored_warps_render() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 32, 32));
    let ctx = app.ctx().clone();
    app.run("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.run("layer.smartObjects.warp", json!({"style": "cylinder", "values": [8, 32, 32, 8, 0.5, 0.5, 0.85], "rect": [8, 8, 32, 32]})).unwrap();
    begin(&mut app, &ctx).unwrap();
    let texels = |app: &PhotocraftApp| app.transform_preview.as_ref().unwrap().textures.size();
    let rect = |app: &PhotocraftApp| rect_of(open(app));
    let (warped, box0) = (texels(&app), rect(&app));
    assert!(warped[1] > 24 && box0[3] > 32.0, "the render with the warp hangs below the box: {warped:?} {box0:?}");
    enter_warp(&mut app, &ctx);
    settle(&mut app);
    assert_eq!((texels(&app), rect(&app)), ([24, 24], [8.0, 8.0, 32.0, 32.0]), "the source over the warp box");
    leave_warp(&mut app);
    settle(&mut app);
    assert!(open(&app).session.warp().is_none());
    assert_eq!((texels(&app), rect(&app)), (warped, box0), "back to the render with the warp");
    enter_warp(&mut app, &ctx);
    settle(&mut app);
    assert_eq!((texels(&app), rect(&app)), ([24, 24], [8.0, 8.0, 32.0, 32.0]), "and back again, without a re-render");
    let _ = intercept(&mut app, "edit.undo", &json!({}));
    assert!(open(&app).session.warp().is_none());
    assert_eq!((texels(&app), rect(&app)), (warped, box0), "undo into Free Transform");
    let _ = intercept(&mut app, "edit.redo", &json!({}));
    assert_eq!((texels(&app), rect(&app)), ([24, 24], [8.0, 8.0, 32.0, 32.0]), "redo into Warp");
    leave_warp(&mut app);
    assert_eq!((texels(&app), rect(&app)), (warped, box0), "leaving after a redo");
}

/// A cylinder on a pixel layer commits as previewed: the pixels wrap round between the
/// silhouettes and the ones on the back are hidden.
#[test]
fn a_cylinder_commits_the_wrapped_pixels() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 32, 32));
    let app_ctx = app.ctx().clone();
    begin_warp(&mut app, &app_ctx).unwrap();
    let b = rect_of(open(&app));
    // Silhouettes pulled in to x 12..28: the square's outer columns go round the back.
    let w = Warp::cylinder(&[12.0, 29.0, 28.0, 8.0, 0.25, 0.25, 0.5], b).unwrap();
    set_warp(&mut app, w);
    commit(&mut app);
    assert!(app.ui.transform.is_none(), "{}", app.ui.status);
    let st = app.session.active().unwrap();
    let s = st.doc.layer(st.active_layer.unwrap()).unwrap().surface().unwrap();
    let alpha = |x: i32, y: i32| {
        let mut p = [0.0f32; 4];
        s.read_pixel(x, y, &mut p);
        p[3]
    };
    assert!(alpha(20, 20) > 0.99, "the front is covered: {}", alpha(20, 20));
    assert!(alpha(9, 20) < 0.01 && alpha(31, 20) < 0.01, "nothing outside the silhouettes: {} {}", alpha(9, 20), alpha(31, 20));
    // The upper arc's front dips below the top edge at the centre, so the top row there is clear.
    assert!(alpha(20, 9) < 0.2, "the top bows down in the middle: {}", alpha(20, 9));
    assert!(alpha(13, 9) > 0.5, "and stays up at the silhouettes: {}", alpha(13, 9));
}

/// #3592: with several layers in the box, an opacity or visibility edit made while it is open shows in the moving
/// pixels at once, and the layers stay hidden under the box.
#[test]
fn a_multi_layer_box_follows_opacity_and_visibility_edits() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    let red = app.session.active().unwrap().active_layer.unwrap();
    app.session.execute("layer.new.layer", json!({})).unwrap();
    app.session
        .edit("paint", |doc, a| {
            doc.layer_mut(a.unwrap()).unwrap().surface_mut().unwrap().fill_rect(photocraft_geom::Rect::new(40, 40, 56, 56), &[0.0, 0.0, 1.0, 1.0]);
            Ok(())
        })
        .unwrap();
    let blue = app.session.active().unwrap().active_layer.unwrap();
    app.session.execute("layer.select", json!({"layer": red.0, "mode": "add"})).unwrap();
    app.sync_views();
    begin(&mut app, &egui::Context::default()).unwrap();
    let alpha = |app: &PhotocraftApp, x: usize, y: usize| {
        let img = app.transform_preview.as_ref().unwrap().textures.level_image(0).expect("the moving pixels").0;
        texel_alpha(&img, x, y)
    };
    // The box is (8, 8)-(56, 56): red at its top-left texel, blue at (32, 32) onwards.
    assert_eq!(alpha(&app, 0, 0), 255);
    assert_eq!(alpha(&app, 40, 40), 255);
    app.session
        .edit("opacity", |doc, _| {
            doc.layer_mut(red).unwrap().opacity = 0.5;
            doc.layer_mut(blue).unwrap().visible = false;
            Ok(())
        })
        .unwrap();
    follow_edits(&mut app);
    let a = alpha(&app, 0, 0);
    assert!(a > 0 && a < 255, "half-opaque red: {a}");
    assert_eq!(alpha(&app, 40, 40), 0, "hidden blue drops out of the preview");
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(!pv.doc.layer(red).unwrap().visible && !pv.doc.layer(blue).unwrap().visible, "both still hidden under the box");
    assert_eq!(app.ui.transform.as_ref().unwrap().layers, vec![red.0, blue.0]);
}

/// #9974: the click waiting for the commit acts on the layer selected when it was made: no other
/// layer can be picked while the commit runs (the engine refuses document commands meanwhile).
#[test]
fn a_waiting_new_layer_click_keeps_the_layer_it_was_made_on() {
    let (mut app, placed, ..) = moved_place();
    let below = app.session.active().unwrap().doc.layers.iter().map(|l| l.id).find(|id| *id != placed).unwrap();
    let before: Vec<_> = app.session.active().unwrap().doc.layers.iter().map(|l| l.id).collect();
    app.run("layer.new.layer", json!({})).unwrap();
    let err = app.run("layer.select", json!({"layer": below.0})).unwrap_err();
    assert!(err.contains("still running"), "{err}");
    land_jobs(&mut app);
    let st = app.session.active().unwrap();
    let order: Vec<_> = st.doc.layers.iter().map(|l| l.id).collect();
    let new = *order.iter().find(|id| !before.contains(id)).expect("the new layer");
    let at = |id| order.iter().position(|l| *l == id).unwrap();
    assert_eq!(at(new), at(placed) + 1, "the new layer sits right above the layer selected at the click: {order:?}");
    assert_eq!(st.active_layer, Some(new));
}

/// #15547: once Escape or Enter ends Free Transform, the options bar shows the active tool's members again in the
/// next frame, not the transform fields.
#[test]
fn ending_the_transform_brings_back_the_tools_options_bar() {
    use egui_kittest::kittest::Queryable as _;
    for key in [egui::Key::Escape, egui::Key::Enter] {
        let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
        app.ui.tool = Tool::Gradient;
        let mut h = harness(app, egui::vec2(1400.0, 900.0));
        h.run_steps(4);
        let ctx = h.ctx.clone();
        crate::menus::invoke(h.state_mut(), &ctx, "edit.freeTransform", json!({})).unwrap();
        h.run_steps(2);
        assert!(h.query_by_label("Reverse").is_none(), "the transform fields replace the Gradient members");
        h.key_press(key);
        h.run_steps(2);
        assert!(h.state().ui.transform.is_none(), "{key:?} ended the transform");
        assert!(h.query_by_label("Reverse").is_some(), "after {key:?} the Gradient members are back");
    }
}

/// #15971: turning off "Maintain aspect ratio" in the options bar survives a restart: the click is
/// saved with the tool options and a fresh app restores the link off.
#[test]
fn the_aspect_link_stays_off_after_a_restart() {
    use egui_kittest::kittest::Queryable as _;
    let app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    assert!(app.ui.tool_options.transform.aspect_linked, "the link starts on");
    let mut h = harness(app, egui::vec2(1400.0, 900.0));
    h.run_steps(4);
    let ctx = h.ctx.clone();
    crate::menus::invoke(h.state_mut(), &ctx, "edit.freeTransform", json!({})).unwrap();
    h.run_steps(2);
    // The Properties panel's Transform section has a link of its own; the options bar's is the top one.
    let links = h.query_all_by_label("Maintain aspect ratio");
    links.min_by(|a, b| a.rect().min.y.total_cmp(&b.rect().min.y)).unwrap().click();
    h.run_steps(2);
    assert!(!h.state().ui.tool_options.transform.aspect_linked, "the click turned the link off");
    crate::tool_memory::persist(h.state_mut(), &ctx);
    let saved = h.state().session.prefs().tool_options.clone();

    let mut restarted = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    restarted.session.prefs.edit(|p| p.tool_options = saved);
    crate::tool_memory::restore(&mut restarted);
    assert!(!restarted.ui.tool_options.transform.aspect_linked, "the link is still off after a restart");
}

#[test]
fn save_copy_via_the_menu_writes_the_committed_transform() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("moved.psd");
    let square = photocraft_geom::Rect::new(8, 8, 24, 24);
    let mut app = app_with_square(64, square);
    app.background_jobs = false;
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    set_quad(&mut app, corners([16.0, 8.0, 32.0, 24.0]));
    assert!(app.has_unsaved_work());
    assert!(app.run("file.saveACopy", json!({"path":path})).is_err());
    assert!(!path.exists());
    crate::menus::invoke(&mut app, &ctx, "file.saveACopy", json!({"path":path})).unwrap();
    assert!(app.ui.transform.is_none());
    let bytes = std::fs::read(&path).unwrap();
    let doc = photocraft_io::import(path.to_str().unwrap(), &bytes).unwrap().document;
    assert!(doc.layers.iter().any(|layer| layer.surface().is_some_and(|s| s.content_bounds() == square.translate(8, 0))));
}

/// #15548: Free Transform on an unturned, unskewed box shows the horizontal skew as "0", not "-0". The field's value
/// reads the unit it draws after the number.
#[test]
fn an_unskewed_box_shows_its_horizontal_skew_as_zero() {
    use egui_kittest::kittest::Queryable as _;
    let mut h = harness(app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24)), egui::vec2(1400.0, 900.0));
    h.run_steps(4);
    let ctx = h.ctx.clone();
    crate::menus::invoke(h.state_mut(), &ctx, "edit.freeTransform", json!({})).unwrap();
    h.run_steps(2);
    assert_eq!(h.get_by_label("Horizontal skew").value().as_deref(), Some("0 °"));
}

#[path = "warp_remove_split_tests.rs"]
mod warp_remove_split_tests;

#[path = "group_warp_greyed_tests.rs"]
mod group_warp_greyed_tests;

#[path = "warp_bend_handle_tests.rs"]
mod warp_bend_handle_tests;

// ---- A smart object's box keeps referencing its own bounds ----

/// The smart object on the active layer.
fn active_smart(app: &PhotocraftApp) -> photocraft_doc::SmartObject {
    let st = app.session.active().unwrap();
    match &st.doc.layer(st.active_layer.unwrap()).unwrap().content {
        photocraft_doc::LayerContent::Smart(sm) => sm.clone(),
        _ => panic!("not a smart object"),
    }
}

/// A smart object scaled to half and turned 30 degrees by `edit.transform`.
fn turned_smart_object() -> Box<PhotocraftApp> {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.session.execute("edit.transform", json!({"scaleX": 50, "scaleY": 50, "rotate": 30})).unwrap();
    app.sync_views();
    app
}

/// The Free Transform of a smart object that was rotated and committed reopens on the object: its box is
/// turned with it, its fields (read off the frame and the box) are relative to the original placement, and
/// committing it untouched records the identity step without changing the placement.
#[test]
fn a_turned_smart_object_reopens_aligned_and_records_an_untouched_step() {
    let mut app = turned_smart_object();
    let (before, steps) = (active_smart(&app), app.session.active().unwrap().history.past_len());
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let t = open(&app);
    let q = quad_of(t);
    let top = (q[1][1] - q[0][1]).atan2(q[1][0] - q[0][0]);
    let turned = before.transform.m[1].atan2(before.transform.m[0]);
    assert!(top.abs() > 1e-3 && (top - turned).abs() < 1e-6, "the box's top edge runs along the object's turned x axis: {top} vs {turned}");
    let r = rect_of(t);
    let scale = (q[1][0] - q[0][0]).hypot(q[1][1] - q[0][1]) / (r[2] - r[0]);
    assert!((scale - before.transform.m[0].hypot(before.transform.m[1])).abs() < 1e-6, "the width is the object's cumulative scale");
    assert!(t.untouched() && t.doc_map().is_some(), "opened as the object is");
    commit(&mut app);
    assert!(!app.ui.status_error, "{}", app.ui.status);
    assert!(app.ui.transform.is_none(), "the box closed");
    let history = &app.session.active().unwrap().history;
    assert_eq!(history.past_len(), steps + 1, "the identity transform is recorded");
    assert_eq!(history.undo_label(), Some("Free Transform"));
    assert_eq!(active_smart(&app).transform, before.transform, "the placement is as it was");
}

/// Scaling the reopened box composes onto the placement once: the object ends where the box it showed was
/// scaled to, with its rotation kept (not applied twice).
#[test]
fn scaling_a_reopened_smart_object_box_keeps_its_rotation() {
    let mut app = turned_smart_object();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let (opened, pivot) = (quad_of(open(&app)), open(&app).session.pivot());
    let want = opened.map(|[x, y]| [pivot.x + 2.0 * (x - pivot.x), pivot.y + 2.0 * (y - pivot.y)]);
    scale_box(&mut app, 2.0, 2.0);
    assert!(!open(&app).untouched());
    commit(&mut app);
    assert!(!app.ui.status_error, "{}", app.ui.status);
    let st = app.session.active().unwrap();
    let layer = st.doc.layer(st.active_layer.unwrap()).unwrap();
    let (s, _) = photocraft_engine::smart_cmds::placed_box(&st.doc, layer).expect("still a smart object with a box");
    let h = photocraft_engine::smart_cmds::placement(&active_smart(&app));
    for (corner, want) in [(s[0], s[1]), (s[2], s[1]), (s[2], s[3]), (s[0], s[3])].into_iter().zip(want) {
        let got = h.apply(corner.0, corner.1);
        assert!((got.0 - want[0]).abs() < 1e-6 && (got.1 - want[1]).abs() < 1e-6, "{corner:?} lands on {got:?}, not {want:?}");
    }
}

/// A placed object can be moved back to its source rectangle. The framework regards that quad
/// as its own identity, but it is a real change from the object's opened placement.
#[test]
fn a_placed_smart_object_can_transform_back_to_its_source_rectangle() {
    let mut app = turned_smart_object();
    let ctx = app.ctx().clone();
    let before = active_smart(&app);
    let steps = app.session.active().unwrap().history.past_len();
    begin(&mut app, &ctx).unwrap();
    assert!(super::unsaved_transform(&app).is_none(), "opening a placed box alone does not prompt for a save");
    let rect = open(&app).session.rect();
    let target = BoxState::from_rect(rect);
    box_events(&mut app, 1, &[target]);
    settle(&mut app);
    assert!(!open(&app).untouched());
    assert!(open(&app).session.is_untouched(), "the framework sees its source rectangle");
    assert_eq!(super::unsaved_transform(&app), Some(app.session.active().unwrap().doc.id), "restoring source placement is an edit");
    commit(&mut app);
    assert!(!app.ui.status_error, "{}", app.ui.status);
    assert!(app.ui.transform.is_none());
    assert_eq!(app.session.active().unwrap().history.past_len(), steps + 1);
    let after = active_smart(&app);
    assert_ne!(after.transform, before.transform);
    let h = photocraft_engine::smart_cmds::placement(&after);
    for p in BoxState::from_rect(rect).quad {
        let got = h.apply(p.x, p.y);
        assert!((got.0 - p.x).abs() < 1e-6 && (got.1 - p.y).abs() < 1e-6, "source point {p:?} maps to {got:?}");
    }
}

/// Entering Warp from a smart object's box keeps the session's undo steps: the mesh starts where the box had
/// carried the layer, Undo leaves Warp for the box as it was and then takes back the scale made before it, and
/// leaving Warp returns to that box too.
#[test]
fn entering_warp_keeps_a_smart_object_box_edits_to_undo() {
    let mut app = turned_smart_object();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let (source, opened) = (rect_of(open(&app)), quad_of(open(&app)));
    // Scaled by a drag, its own undo step.
    let target = open(&app).session.state().scaled_about_pivot(2.0, 2.0);
    box_events(&mut app, 1, &[target]);
    settle(&mut app);
    let scaled = quad_of(open(&app));
    assert_ne!(scaled, opened);
    let (frame, map) = (open(&app).placed.unwrap().frame, open(&app).doc_map().unwrap());
    enter_warp(&mut app, &ctx);
    settle(&mut app);
    for at in BoxState::from_rect(frame).quad {
        let (got, want) = (session_warp(&app).warp.map(at.x, at.y), map.apply(at));
        assert!((got.0 - want.x).abs() < 1e-6 && (got.1 - want.y).abs() < 1e-6, "the mesh follows the scaled box: {got:?} vs {want:?}");
    }
    let _ = intercept(&mut app, "edit.undo", &json!({}));
    let t = open(&app);
    assert!(t.session.warp().is_none(), "Undo left Warp");
    assert_eq!((rect_of(t), quad_of(t)), (source, scaled), "the scaled box over the object");
    let _ = intercept(&mut app, "edit.undo", &json!({}));
    assert_eq!(quad_of(open(&app)), opened, "the scale is taken back");
    assert!(open(&app).untouched());
    let _ = intercept(&mut app, "edit.redo", &json!({}));
    let _ = intercept(&mut app, "edit.redo", &json!({}));
    assert!(open(&app).session.warp().is_some(), "Redo reaches Warp again");
    leave_warp(&mut app);
    let t = open(&app);
    assert_eq!((rect_of(t), quad_of(t)), (source, scaled), "leaving Warp gives back the turned box");
    assert!(t.doc_map().is_some());
}

/// Under a perspective placement the reopened box's reference point is where the contents' centre lands, not
/// the average of the box's corners.
#[test]
fn a_perspective_smart_object_box_pivots_on_its_mapped_centre() {
    let mut app = app_with_square(64, photocraft_geom::Rect::new(8, 8, 24, 24));
    app.session.execute("layer.smartObjects.convertToSmartObject", json!({})).unwrap();
    app.session.execute("edit.transform", json!({"quad": [[8, 8], [40, 16], [40, 32], [8, 40]]})).unwrap();
    app.sync_views();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let t = open(&app);
    let (s, pivot, q) = (rect_of(t), t.session.pivot(), quad_of(t));
    let centre = photocraft_engine::smart_cmds::placement(&active_smart(&app)).apply((s[0] + s[2]) / 2.0, (s[1] + s[3]) / 2.0);
    assert!((pivot.x - centre.0).abs() < 1e-6 && (pivot.y - centre.1).abs() < 1e-6, "{pivot:?} vs {centre:?}");
    let average = q.iter().map(|p| p[0] / 4.0).sum::<f64>();
    assert!((pivot.x - average).abs() > 1.0, "the placement is in perspective, so the corners' average is elsewhere");
}

/// A paragraph's box frames the session, but the preview keeps the letters that draw outside it
/// (descenders below the last line), and Warp reads the texels over the frame again.
#[test]
fn a_paragraphs_preview_keeps_letters_outside_its_text_box() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 600, "height": 400})).unwrap();
    app.sync_views();
    app.run("type.create", json!({"text": "gjpqy", "size": 60, "x": 100, "y": 150, "box": [100, 100, 500, 60]})).unwrap();
    let ctx = app.ctx().clone();
    begin(&mut app, &ctx).unwrap();
    let frame = rect_of(open(&app));
    let pv = app.transform_preview.as_ref().unwrap();
    let texture = pv.texture_rect.expect("the letters reach past the box");
    let covers =
        f64::from(texture.x0) <= frame[0] && f64::from(texture.y0) <= frame[1] && f64::from(texture.x1) >= frame[2] && f64::from(texture.y1) >= frame[3];
    assert!(covers, "the texture covers the box and what hangs outside it: {texture:?} vs {frame:?}");
    let t = open(&app);
    let quad = super::draw::texture_quad(t, pv);
    let (top, bottom) = (quad.iter().map(|p| p.y).fold(f64::MAX, f64::min), quad.iter().map(|p| p.y).fold(f64::MIN, f64::max));
    assert!(top < frame[1] || bottom > frame[3], "the texture is drawn past the frame: {quad:?}");
    enter_warp(&mut app, &ctx);
    let pv = app.transform_preview.as_ref().unwrap();
    assert!(pv.texture_rect.is_none(), "Warp stretches the texels over the frame, so they are read over it");
    // The committed Warp Text bends the laid-out lines, not the box: the preview's mesh does too.
    let bounds = open(&app).session.warp().expect("Warp mode").warp.bounds;
    assert!(bounds != frame, "the warp is over the lines, not the box: {bounds:?} vs {frame:?}");
    leave_warp(&mut app);
    let pv = app.transform_preview.as_ref().unwrap();
    assert_eq!(pv.texture_rect, Some(texture), "back in the box, the letters outside it are shown again");
}

/// An emptied paragraph keeps its text box but has nothing Free Transform can move: the Move
/// tool shows no controls for it, as `begin` refuses it.
#[test]
fn an_emptied_paragraph_shows_no_transform_controls() {
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), crate::Services::default());
    app.session.execute("file.new", json!({"width": 600, "height": 400})).unwrap();
    app.sync_views();
    let id = app.run("type.create", json!({"text": "gjpqy", "size": 60, "x": 100, "y": 150, "box": [100, 100, 500, 60]})).unwrap()["layer"].as_u64().unwrap();
    app.ui.tool = crate::state::Tool::Move;
    app.ui.tool_options.move_show_transform = true;
    assert!(crate::canvas::transform_controls_frame(&app).is_some(), "the paragraph shows its box");
    app.run("type.edit", json!({"layer": id, "text": ""})).unwrap();
    let ctx = app.ctx().clone();
    assert!(begin(&mut app, &ctx).is_err(), "Free Transform refuses the emptied paragraph");
    assert!(crate::canvas::transform_controls_frame(&app).is_none(), "so the Move tool shows no controls for it");
}

#[cfg(test)]
#[path = "warp_type_defaults_tests.rs"]
mod warp_type_defaults_tests;

#[path = "../../free_transform_smart_filter_preview_tests.rs"]
mod free_transform_smart_filter_preview_tests;

#[test]
fn an_unsynced_mask_edit_rebuilds_the_held_translation_texels() {
    use craft::imaging::ui::transform_preview::StyledBudget;
    let side = StyledBudget::MIN_PIXELS.sqrt() as u32;
    let mut group = inversion_window(1.);
    group.opacity = 0.26;
    let (doc, red) = red_under(side + 1, side, vec![group]);
    let mut app = transform_red(doc, red);
    let initial = *open(&app).session.state();
    let synced = app.transform_preview.as_ref().unwrap().follow.as_ref().unwrap().revision;
    let before = moving_image(&app).pixels.clone();
    box_events(&mut app, 1, &[initial.moved(Vec2::new(1., 0.))]);
    settle(&mut app);
    super::clip::prepare_translation(&mut app, 1.);
    let moved = moving_image(&app);
    assert!(moved.pixels.iter().all(|&c| c == Color32::RED));
    assert_eq!(moved.size, [side as usize + 1, side as usize]);
    app.run("edit.undo", json!({})).unwrap();
    app.run("layer.setProps", json!({"layer": red.0, "blend": "Multiply"})).unwrap();
    app.run("layer.layerMask.hideAll", json!({"layer": red.0})).unwrap();
    let live = app.session.active().unwrap();
    assert!(live.revision > synced);
    assert_eq!(app.transform_preview.as_ref().unwrap().follow.as_ref().unwrap().revision, synced);
    let rgba = photocraft_compose::flatten(&live.doc).to_rgba8();
    assert!(rgba.pixels.as_chunks::<4>().0.iter().all(|p| p[3] == 0));
    let fresh = moving_image(&transform_red((*live.doc).clone(), red));
    assert!(fresh.pixels.iter().all(|c| c.a() == 0));
    super::clip::prepare_translation(&mut app, 1.);
    let shown = moving_image(&app);
    assert_eq!(shown.size, fresh.size);
    assert!(shown.pixels == fresh.pixels, "unsynced mask edit must rebuild the held texels");
    assert!(shown.pixels.iter().all(|c| c.a() == 0));
    assert!(shown.pixels != before && shown.pixels != moved.pixels);
}

#[test]
fn an_original_grid_child_keeps_its_pixel_mask_and_density() {
    use photocraft_color::{BlendMode, PixelFormat};
    use photocraft_doc::Layer;
    let mut errors = vec![];
    for (mask_kind, threshold) in [("white23", true), ("white23", false), ("white100", true), ("blackDisabled", true)] {
        let mut e = Layer::raster("empty", PixelFormat::RGBA8);
        e.clipped = true;
        e.blend = BlendMode::Multiply;
        let eid = e.id;
        let mut group = inversion_window(1.);
        let gid = group.id;
        group.children_mut().unwrap().clear();
        let (doc, red) = red_under(29, 37, vec![e, group]);
        assert_eq!(doc.layers[1].id, eid);
        let mut setup = select_red(doc, gid);
        setup.run("layer.newAdjustmentLayer.invert", json!({})).unwrap();
        let inv = setup.session.active().unwrap().active_layer.unwrap();
        setup.run("layer.layerMask.delete", json!({"layer": inv.0})).unwrap();
        setup.run("layer.vectorMask.edit", json!({"layer": gid.0, "density": 50})).unwrap();
        setup.run("layer.setProps", json!({"layer": gid.0, "opacity": 0.45})).unwrap();
        setup.run("layer.layerMask.revealAll", json!({"layer": inv.0})).unwrap();
        match mask_kind {
            "white23" => {
                setup.run("layer.layerMask.edit", json!({"layer": inv.0, "density": 23})).unwrap();
            }
            "blackDisabled" => {
                setup.run("layer.layerMask.hideAll", json!({"layer": inv.0})).unwrap();
                setup.run("layer.layerMask.edit", json!({"layer": inv.0, "density": 23})).unwrap();
                setup.run("layer.layerMask.enabled", json!({"layer": inv.0, "enabled": false})).unwrap();
            }
            _ => {}
        }
        if threshold {
            setup.run("layer.newAdjustmentLayer.threshold", json!({"level": 100})).unwrap();
            let th = setup.session.active().unwrap().active_layer.unwrap();
            setup.run("layer.layerMask.delete", json!({"layer": th.0})).unwrap();
            setup.run("layer.moveTo", json!({"layer": th.0, "target": gid.0, "position": "above"})).unwrap();
        }
        setup.run("layer.select", json!({"layer": red.0})).unwrap();
        let d = setup.session.active().unwrap().doc.clone();
        let ls = &d.layers;
        let g = &ls[2];
        let adj = &g.children().unwrap()[0];
        let m = adj.mask.as_ref().unwrap();
        let (pixel, enabled, density) = match mask_kind {
            "white23" => (1., true, 0.23),
            "white100" => (1., true, 1.),
            _ => (0., false, 0.23),
        };
        assert!(m.enabled == enabled && (m.density - density).abs() < 1e-6 && m.feather == 0.);
        assert!((0..37).all(|y| (0..29).all(|x| m.surface.sample_channel(x, y, 0) == pixel)));
        assert!((0..37).all(|y| (0..29).all(|x| (m.value(x, y) - 1.).abs() < 1e-6)));
        let coverage = photocraft_compose::masks::combined_mask(g, d.bounds()).unwrap();
        assert_eq!(coverage.format(), photocraft_rgb8::masks::cache::FORMAT);
        assert!((coverage.sample_channel(27, 9, 0) - 0.5000076).abs() < 1e-5);
        let original = photocraft_compose::flatten(&d).to_rgba8();
        for dx in [0, 1] {
            for run in ["first", "cold"] {
                let mut app = select_red((*d).clone(), red);
                let ctx = app.ctx().clone();
                PhotocraftApp::setup_context(&ctx, Default::default());
                crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
                let tx = open(&app).id;
                let rev = app.session.active().unwrap().revision;
                let mut frame = Submitted::default();
                let before = quad_of(open(&app));
                assert_eq!(before, corners([0., 0., 29., 37.]));
                let mut frames = vec![];
                let phases: &[&str] = if dx == 0 { &["initial", "warp", "hot", "back"] } else { &["initial", "translated"] };
                for &phase in phases {
                    if phase == "translated" && dx != 0 {
                        let q = open(&app).session.state().moved(Vec2::new(dx as f64, 0.));
                        box_events(&mut app, 1, &[q]);
                        settle(&mut app);
                    }
                    if phase == "warp" {
                        crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
                    }
                    if phase == "back" {
                        app.run("edit.undo", json!({})).unwrap();
                    }
                    end_if_left(&mut app);
                    follow_edits(&mut app);
                    let st = app.session.active().unwrap();
                    assert_eq!(st.selected_layers(), &[red]);
                    assert_eq!(st.revision, rev);
                    assert_eq!(open(&app).id, tx);
                    assert_eq!(open(&app).session.warp().is_some(), phase == "warp" || phase == "hot");
                    let shown = frame.read(&mut app, phase);
                    assert!(shown == frame.read(&mut app, phase));
                    frames.push((phase, shown));
                }
                let current = if dx != 0 {
                    commit(&mut app);
                    let after = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
                    app.run("edit.undo", json!({})).unwrap();
                    Some(after)
                } else {
                    None
                };
                for (phase, shown) in frames {
                    let expected = if phase == "translated" { current.as_ref().unwrap() } else { &original }.pixels.as_chunks::<4>().0;
                    let mut diff = [0usize; 6];
                    for (a, b) in shown.iter().zip(expected) {
                        let c = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_array();
                        diff[0] += usize::from(*a != c);
                        let straight = Color32::from_rgba_premultiplied(a[0], a[1], a[2], a[3]).to_srgba_unmultiplied();
                        diff[5] += usize::from(straight != *b);
                        diff[1] += usize::from(a[3] != b[3]);
                        diff[2] += usize::from(a[3] > 0 && a[..3] != b[..3]);
                        diff[3] += usize::from(b[3] > 0 && a[..3] != b[..3]);
                        diff[4] += usize::from(a[3] > 0 && b[3] > 0 && a[..3] != b[..3]);
                    }
                    eprintln!("AB2 {mask_kind}/{threshold}/{dx}/{run} {phase} diff={diff:?}");
                    if diff[0] != 0 {
                        errors.push((mask_kind, threshold, dx, run, phase, diff));
                    }
                }
            }
        }
    }
    assert!(errors.is_empty(), "{errors:?}");
}

/// The fixed context of one deferred-grid render's phases.
struct GridPhase<'a> {
    ctx: &'a egui::Context,
    frame: Submitted,
    dx: i32,
    red: photocraft_doc::LayerId,
    tx: u64,
    rev: u64,
    before: [[f64; 2]; 4],
}

/// Read every phase of one deferred-grid render, keeping the same command order, state
/// assertions, quad checks, repeated read and collected frames.
fn deferred_grid_phase_images(app: &mut PhotocraftApp, c: GridPhase<'_>) -> Vec<(&'static str, Vec<[u8; 4]>)> {
    let (ctx, mut frame, dx, red, tx, rev, before) = (c.ctx, c.frame, c.dx, c.red, c.tx, c.rev, c.before);
    let mut frames = vec![];
    let phases: &[&str] = if dx == 0 { &["initial", "warp", "back"] } else { &["initial", "translated"] };
    for &phase in phases {
        if phase == "translated" && dx != 0 {
            let q = open(app).session.state().moved(Vec2::new(dx as f64, 0.));
            box_events(app, 1, &[q]);
            settle(app);
        }
        if phase == "warp" {
            crate::menus::invoke(app, ctx, "edit.transform.warp", json!({})).unwrap();
        }
        if phase == "back" {
            app.run("edit.undo", json!({})).unwrap();
        }
        end_if_left(app);
        follow_edits(app);
        let st = app.session.active().unwrap();
        assert_eq!(st.selected_layers(), &[red]);
        assert_eq!(st.revision, rev);
        assert!(st.doc.selection.is_none() && open(app).target.is_none() && !open(app).selection);
        assert_eq!(open(app).id, tx);
        assert_eq!(open(app).session.warp().is_some(), phase == "warp");
        let delta = if phase == "initial" { 0. } else { dx as f64 };
        assert_eq!(quad_of(open(app)), before.map(|[x, y]| [x + delta, y]));
        let shown = frame.read(app, phase);
        assert!(shown == frame.read(app, phase));
        frames.push((phase, shown));
    }
    frames
}

/// The labels of one deferred-grid frame's diagnostics.
struct GridFrame<'a> {
    blend: photocraft_color::BlendMode,
    visible: bool,
    threshold: bool,
    dx: i32,
    run: &'a str,
    phase: &'a str,
}

/// The six difference counts, mismatched indices and sampled spots of one deferred-grid frame,
/// with the same diagnostic output and the same `errors` record appended by the caller.
fn deferred_grid_diffs(c: GridFrame<'_>, shown: &[[u8; 4]], expected: &[[u8; 4]]) -> [usize; 6] {
    let (blend, visible, threshold, dx, run, phase) = (c.blend, c.visible, c.threshold, c.dx, c.run, c.phase);
    let mut diff = [0usize; 6];
    let mut idx = Vec::new();
    for (i, (a, b)) in shown.iter().zip(expected).enumerate() {
        let c = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_array();
        diff[0] += usize::from(*a != c);
        let straight = Color32::from_rgba_premultiplied(a[0], a[1], a[2], a[3]).to_srgba_unmultiplied();
        diff[5] += usize::from(straight != *b);
        if *a != c {
            idx.push(i);
        }
        diff[1] += usize::from(a[3] != b[3]);
        diff[2] += usize::from(a[3] > 0 && a[..3] != b[..3]);
        diff[3] += usize::from(b[3] > 0 && a[..3] != b[..3]);
        diff[4] += usize::from(a[3] > 0 && b[3] > 0 && a[..3] != b[..3]);
    }
    let spots = |v: &[[u8; 4]]| [8, 25, 27].map(|x| v[x + 9 * 29]);
    eprintln!("AB {blend:?}/{visible}/{threshold}/{dx}/{run} {phase} diff={diff:?} image={:?} doc={:?}", spots(shown), spots(expected));
    if !idx.is_empty() && run == "first" {
        eprintln!("AB idx {threshold} {dx} {phase} {idx:?}");
    }
    diff
}

/// The documented fixture state of one deferred-grid case: the layer order, the group's mask and
/// its child's mask, the optional threshold, and the combined coverage diagnostics.
struct GridFixture {
    blend: photocraft_color::BlendMode,
    visible: bool,
    threshold: bool,
    red: photocraft_doc::LayerId,
    eid: photocraft_doc::LayerId,
    gid: photocraft_doc::LayerId,
    inv: photocraft_doc::LayerId,
    th: Option<photocraft_doc::LayerId>,
}

fn check_deferred_grid_fixture(d: &photocraft_doc::Document, c: GridFixture) {
    let GridFixture { blend, visible, threshold, red, eid, gid, inv, th } = c;
    let ls = &d.layers;
    assert_eq!(ls.len(), 3 + usize::from(threshold));
    assert_eq!((ls[0].id, ls[1].id, ls[2].id), (red, eid, gid));
    assert!(ls[1].clipped && ls[1].visible == visible && ls[1].blend == blend && ls[1].surface().unwrap().tile_count() == 0);
    let mask = ls[2].vector_mask.as_ref().unwrap();
    assert!(ls[2].blend == photocraft_color::BlendMode::PassThrough && ls[2].opacity == 0.46 && mask.feather == 1. && mask.density == 0.5 && mask.enabled);
    assert_eq!(ls[2].children().unwrap().len(), 1);
    let adj = &ls[2].children().unwrap()[0];
    assert!(
        adj.id == inv
            && matches!(adj.content, LayerContent::Adjustment(photocraft_doc::Adjustment::Invert))
            && adj.opacity == 0.9
            && adj.vector_mask.is_none()
            && !adj.clipped
            && adj.visible
    );
    let m = adj.mask.as_ref().unwrap();
    assert!(m.enabled && m.feather == 0. && m.density == 0.23);
    assert!((0..37).all(|y| (0..29).all(|x| m.surface.sample_channel(x, y, 0) == 0.)));
    eprintln!("AB child={inv:?} opacity={} density={} pixel={} mask={:?}", adj.opacity, m.density, m.surface.sample_channel(25, 9, 0), m.surface.format());
    if let Some(id) = th {
        assert!(ls[3].id == id && ls[3].visible && ls[3].mask.is_none() && ls[3].vector_mask.is_none() && !ls[3].clipped);
        assert!(matches!(ls[3].content,LayerContent::Adjustment(photocraft_doc::Adjustment::Threshold{level}) if level==93./255.));
    }
    let coverage = photocraft_compose::masks::combined_mask(&ls[2], d.bounds()).unwrap();
    let f = coverage.sample_channel(25, 9, 0);
    eprintln!(
        "AB setup {blend:?} {visible} {threshold} ids={red:?}/{eid:?}/{gid:?}/{inv:?}/{th:?} format={:?} coverage={f} u16={} gray={}",
        coverage.format(),
        (f * 65535.).round(),
        (f * 255.).round()
    );
}

#[test]
fn a_deferred_child_density_keeps_its_mask_on_the_original_grid() {
    use photocraft_color::{BlendMode, PixelFormat};
    use photocraft_doc::Layer;
    let mut errors = vec![];
    for (blend, visible, threshold) in [(BlendMode::Multiply, true, true), (BlendMode::Multiply, true, false)] {
        let mut e = Layer::raster("empty", PixelFormat::RGBA8);
        e.clipped = true;
        e.blend = blend;
        e.visible = visible;
        let eid = e.id;
        let mut group = inversion_window(1.);
        let gid = group.id;
        group.children_mut().unwrap().clear();
        let (doc, red) = red_under(29, 37, vec![e, group]);
        let mut setup = select_red(doc, gid);
        let create = |setup: &mut PhotocraftApp, cmd: &str, args: serde_json::Value| {
            setup.run(cmd, args).unwrap();
            let st = setup.session.active().unwrap();
            let id = st.active_layer.unwrap();
            assert!(st.doc.layer(id).unwrap().mask.as_ref().unwrap().enabled);
            setup.run("layer.layerMask.delete", json!({})).unwrap();
            assert!(setup.session.active().unwrap().doc.layer(id).unwrap().mask.is_none());
            id
        };
        let inv = create(&mut setup, "layer.newAdjustmentLayer.invert", json!({}));
        setup.run("layer.vectorMask.edit", json!({"layer":gid.0,"density":50})).unwrap();
        setup.run("layer.setProps", json!({"layer":gid.0,"opacity":0.46})).unwrap();
        setup.run("layer.layerMask.hideAll", json!({"layer":inv.0})).unwrap();
        setup.run("layer.layerMask.edit", json!({"layer":inv.0,"density":23})).unwrap();
        setup.run("layer.setProps", json!({"layer":inv.0,"opacity":0.9})).unwrap();
        let th = threshold.then(|| create(&mut setup, "layer.newAdjustmentLayer.threshold", json!({"level":93})));
        if let Some(th) = th {
            setup.run("layer.moveTo", json!({"layer":th.0,"target":gid.0,"position":"above"})).unwrap();
        }
        setup.run("layer.select", json!({"layer":red.0})).unwrap();
        let d = setup.session.active().unwrap().doc.clone();
        check_deferred_grid_fixture(&d, GridFixture { blend, visible, threshold, red, eid, gid, inv, th });
        for dx in [0, 1, -1] {
            for run in ["first", "cold"] {
                let mut app = select_red((*d).clone(), red);
                let ctx = app.ctx().clone();
                PhotocraftApp::setup_context(&ctx, Default::default());
                crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
                let tx = open(&app).id;
                let rev = app.session.active().unwrap().revision;
                let frame = Submitted::default();
                let original = photocraft_compose::flatten(&d).to_rgba8();
                let before = quad_of(open(&app));
                assert_eq!(before, corners([0., 0., 29., 37.]));
                let frames = deferred_grid_phase_images(&mut app, GridPhase { ctx: &ctx, frame, dx, red, tx, rev, before });
                let current = if dx != 0 {
                    commit(&mut app);
                    let after = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
                    app.run("edit.undo", json!({})).unwrap();
                    let st = app.session.active().unwrap();
                    assert!(st.doc.layers == d.layers && st.doc.selection == d.selection && st.selected_layers() == [red]);
                    assert!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels == original.pixels);
                    Some(after)
                } else {
                    None
                };
                for (phase, shown) in frames {
                    let expected = if phase == "initial" { &original } else { current.as_ref().unwrap_or(&original) }.pixels.as_chunks::<4>().0;
                    let diff = deferred_grid_diffs(GridFrame { blend, visible, threshold, dx, run, phase }, &shown, expected);
                    if diff[0] != 0 {
                        errors.push((blend, visible, threshold, dx, run, phase, diff));
                    }
                }
            }
        }
    }
    assert!(errors.is_empty(), "{errors:?}");
}

/// Compare one drawn frame against the committed render, with the same five difference lists,
/// the sampled spots and both threshold/no-threshold assertions.
fn double_mask_frame_diffs(threshold: bool, dx: i32, kind: &str, shown: &[[u8; 4]], expected: &[[u8; 4]]) {
    let mut premul = Vec::new();
    let mut straight = Vec::new();
    let mut alpha = Vec::new();
    let mut both_visible_rgb = Vec::new();
    let mut round_trip = Vec::new();
    for (i, (a, b)) in shown.iter().zip(expected).enumerate() {
        let shown_straight = Color32::from_rgba_premultiplied(a[0], a[1], a[2], a[3]).to_srgba_unmultiplied();
        let dst = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_array();
        let committed_straight = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_srgba_unmultiplied();
        if shown_straight != committed_straight {
            round_trip.push(i);
        }
        let s = shown_straight;
        if *a != dst {
            premul.push(i);
        }
        if s != *b {
            straight.push(i);
        }
        if s[3] != b[3] {
            alpha.push(i);
        }
        if s[3] > 0 && b[3] > 0 && s[..3] != b[..3] {
            both_visible_rgb.push(i);
        }
    }
    eprintln!(
        "AD commit {threshold} {dx} {kind} premul={} straight_rgba={} alpha={} visible_rgb={} at12={:?} doc12={:?}",
        premul.len(),
        straight.len(),
        alpha.len(),
        both_visible_rgb.len(),
        shown[12 * 29 + 12],
        expected[12 * 29 + 12]
    );
    if threshold {
        assert!(premul.is_empty(), "threshold {dx} {kind} premul differs at {premul:?}");
        assert!(alpha.is_empty(), "threshold {dx} {kind} alpha differs at {alpha:?}");
        assert_eq!(straight, Vec::<usize>::new(), "threshold {dx} {kind} straight RGBA differs");
        let at = 12 * 29 + 12;
        let s = Color32::from_rgba_premultiplied(shown[at][0], shown[at][1], shown[at][2], shown[at][3]).to_srgba_unmultiplied();
        assert_eq!(s, [0, 0, 0, 156], "threshold {dx} {kind} straight at (12,12)");
        assert_eq!(shown[at], [0, 0, 0, 156], "threshold {dx} {kind} premul at (12,12)");
        assert_eq!(expected[at], [0, 0, 0, 156]);
    } else {
        assert!(premul.is_empty(), "no-threshold {dx} {kind} premul differs at {premul:?}");
        assert!(alpha.is_empty(), "no-threshold {dx} {kind} alpha differs");
        assert!(round_trip.is_empty(), "no-threshold {dx} {kind} premultiply round trip differs at {round_trip:?}");
    }
}

/// A translated vector mask and a stationary pixel mask meet a root
/// threshold at the same document pixels as their real commit. The moving
/// texture must not let the adjustment run on the source before that.
#[test]
fn a_translated_double_mask_matches_its_commit_at_the_destination() {
    for threshold in [true, false] {
        let group = inversion_window(1.);
        let gid = group.id;
        let (doc, red) = red_under(29, 37, vec![group]);
        let mut setup = select_red(doc, red);
        setup.run("layer.vectorMask.add", json!({"layer": red.0})).unwrap();
        setup
            .run(
                "layer.vectorMask.edit",
                json!({"layer": red.0, "path": {"subpaths": [{"closed": true, "knots": [[0, 0], [2, 0], [2, 37], [0, 37]]}]}, "feather": 1, "linked": true, "density": 9.8}),
            )
            .unwrap();
        setup.run("layer.layerMask.hideAll", json!({"layer": red.0})).unwrap();
        setup.run("layer.layerMask.edit", json!({"layer": red.0, "density": 20})).unwrap();
        setup.run("layer.layerMask.linked", json!({"layer": red.0, "linked": false})).unwrap();
        setup.run("layer.setProps", json!({"layer": red.0, "opacity": 0.85})).unwrap();
        setup.run("layer.setProps", json!({"layer": gid.0, "opacity": 0.30})).unwrap();
        if threshold {
            setup.run("layer.select", json!({"layer": gid.0})).unwrap();
            setup.run("layer.newAdjustmentLayer.threshold", json!({"level": 108})).unwrap();
            let th = setup.session.active().unwrap().active_layer.unwrap();
            setup.run("layer.layerMask.delete", json!({})).unwrap();
            setup.run("layer.moveTo", json!({"layer": th.0, "target": gid.0, "position": "above"})).unwrap();
        }
        setup.run("layer.select", json!({"layer": red.0})).unwrap();
        let d = setup.session.active().unwrap().doc.clone();
        let layers = &d.layers;
        assert_eq!(layers.len(), 2 + usize::from(threshold));
        let (r, g) = (&layers[0], &layers[1]);
        let (p, v) = (r.mask.as_ref().unwrap(), r.vector_mask.as_ref().unwrap());
        assert!(r.id == red && r.opacity == 0.85 && g.id == gid && g.opacity == 0.30);
        assert!(p.enabled && !p.linked && p.density == 0.20 && v.enabled && v.linked && v.feather == 1. && v.density == 0.098);
        assert!((0..37).all(|y| (0..29).all(|x| p.surface.sample_channel(x, y, 0) == 0.)));
        assert_eq!(v.path.subpaths[0].knots.iter().map(|k| [k.anchor.x, k.anchor.y]).collect::<Vec<_>>(), [[0., 0.], [2., 0.], [2., 37.], [0., 37.]]);
        if threshold {
            let th = &layers[2];
            assert!(th.mask.is_none() && th.vector_mask.is_none() && th.visible && !th.clipped);
            assert!(matches!(th.content, LayerContent::Adjustment(photocraft_doc::Adjustment::Threshold { level }) if level == 108. / 255.));
        }
        let original = photocraft_compose::flatten(&d).to_rgba8();
        let open_session = || {
            let mut app = select_red((*d).clone(), red);
            let ctx = app.ctx().clone();
            PhotocraftApp::setup_context(&ctx, Default::default());
            crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
            app
        };
        let mut live = open_session();
        let origin = *open(&live).session.state();
        let mut live_frame = Submitted::default();
        for dx in [1, 2] {
            let mut cold = open_session();
            let mut cold_frame = Submitted::default();
            let mut frames = Vec::new();
            for (kind, app, frame) in [("live", &mut live, &mut live_frame), ("cold", &mut cold, &mut cold_frame)] {
                box_events(app, dx as u64, &[origin.moved(Vec2::new(dx as f64, 0.))]);
                settle(app);
                end_if_left(app);
                follow_edits(app);
                assert_eq!(quad_of(open(app)), corners([dx as f64, 0., 29. + dx as f64, 37.]));
                let shown = frame.read(app, kind);
                assert!(shown == frame.read(app, "hot"), "repeated draw of {kind} at {dx}");
                assert!(shown == frame.read(app, kind), "stable draw of {kind} at {dx}");
                frames.push((kind, shown));
            }
            commit(&mut cold);
            let committed = photocraft_compose::flatten(&cold.session.active().unwrap().doc).to_rgba8();
            cold.run("edit.undo", json!({})).unwrap();
            assert!(cold.session.active().unwrap().doc.layers == d.layers);
            assert_eq!(photocraft_compose::flatten(&cold.session.active().unwrap().doc).to_rgba8().pixels, original.pixels);
            let expected = committed.pixels.as_chunks::<4>().0;
            for (kind, shown) in frames {
                double_mask_frame_diffs(threshold, dx, kind, &shown, expected);
            }
        }
    }
}

/// A base opacity edit while the placed pass is open keeps the same
/// original texels and the same document result; an upper adjustment edit
/// and a later return to the same box position restore the pass once.
#[test]
fn a_placed_double_mask_reuses_its_source_across_a_base_opacity_edit() {
    let group = inversion_window(1.);
    let gid = group.id;
    let (doc, red) = red_under(29, 37, vec![group]);
    let mut setup = select_red(doc, red);
    setup.run("layer.vectorMask.add", json!({"layer": red.0})).unwrap();
    setup
        .run(
            "layer.vectorMask.edit",
            json!({"layer": red.0, "path": {"subpaths": [{"closed": true, "knots": [[0, 0], [2, 0], [2, 37], [0, 37]]}]}, "feather": 1, "linked": true, "density": 9.8}),
        )
        .unwrap();
    setup.run("layer.layerMask.hideAll", json!({"layer": red.0})).unwrap();
    setup.run("layer.layerMask.edit", json!({"layer": red.0, "density": 20})).unwrap();
    setup.run("layer.layerMask.linked", json!({"layer": red.0, "linked": false})).unwrap();
    setup.run("layer.setProps", json!({"layer": red.0, "opacity": 0.85})).unwrap();
    setup.run("layer.setProps", json!({"layer": gid.0, "opacity": 0.30})).unwrap();
    setup.run("layer.select", json!({"layer": gid.0})).unwrap();
    setup.run("layer.newAdjustmentLayer.threshold", json!({"level": 108})).unwrap();
    let th = setup.session.active().unwrap().active_layer.unwrap();
    setup.run("layer.layerMask.delete", json!({})).unwrap();
    setup.run("layer.moveTo", json!({"layer": th.0, "target": gid.0, "position": "above"})).unwrap();
    setup.run("layer.select", json!({"layer": red.0})).unwrap();
    let mut app = transform_red((*setup.session.active().unwrap().doc).clone(), red);
    let ctx = app.ctx().clone();
    PhotocraftApp::setup_context(&ctx, Default::default());
    let initial = *open(&app).session.state();
    let mut frame = Submitted::default();
    box_events(&mut app, 1, &[initial.moved(Vec2::new(1., 0.))]);
    settle(&mut app);
    end_if_left(&mut app);
    follow_edits(&mut app);
    let shown = frame.read(&mut app, "placed");
    assert!(shown == frame.read(&mut app, "hot"), "stable placed frame");
    let l0 = moving_image(&app);
    // A clean session on the same document, opened at the same box state.
    let fresh_at = |app: &PhotocraftApp, dx: f64| {
        let st = app.session.active().unwrap();
        let mut fresh = select_red((*st.doc).clone(), red);
        let fresh_ctx = fresh.ctx().clone();
        PhotocraftApp::setup_context(&fresh_ctx, Default::default());
        crate::menus::invoke(&mut fresh, &fresh_ctx, "edit.freeTransform", json!({})).unwrap();
        let start = *open(&fresh).session.state();
        let q = start.moved(Vec2::new(dx, 0.));
        box_events(&mut fresh, 1, &[q]);
        settle(&mut fresh);
        end_if_left(&mut fresh);
        follow_edits(&mut fresh);
        assert_eq!(quad_of(open(&fresh)), corners([dx, 0., 29. + dx, 37.]));
        Submitted::default().read(&mut fresh, "fresh")
    };
    assert!(shown == fresh_at(&app, 1.), "placed frame matches a fresh same-state session");
    // Only the base opacity changes: the original L0 object must be reused.
    app.run("layer.setProps", json!({"layer": red.0, "opacity": 0.84})).unwrap();
    follow_edits(&mut app);
    let edited = frame.read(&mut app, "opacity");
    assert!(edited == frame.read(&mut app, "hot"), "stable frame after the base edit");
    assert!(Arc::ptr_eq(&l0, &moving_image(&app)), "base opacity edit keeps the L0 texture");
    assert!(edited == fresh_at(&app, 1.), "base edit matches a fresh same-state session");
    // The open transform session intercepts edit.undo: the opacity stays.
    app.run("edit.undo", json!({})).unwrap();
    assert_eq!(app.session.active().unwrap().doc.layer(red).unwrap().opacity, 0.84);
    assert_eq!(quad_of(open(&app)), corners([0., 0., 29., 37.]));
    follow_edits(&mut app);
    assert!(frame.read(&mut app, "undo") == fresh_at(&app, 0.), "undo at origin matches a fresh session");
    app.run("edit.redo", json!({})).unwrap();
    assert_eq!(quad_of(open(&app)), corners([1., 0., 30., 37.]));
    follow_edits(&mut app);
    assert!(frame.read(&mut app, "redo") == fresh_at(&app, 1.), "redo at right one matches a fresh session");
    // Restore .85 explicitly, then check the displayed frame.
    app.run("layer.setProps", json!({"layer": red.0, "opacity": 0.85})).unwrap();
    assert_eq!(app.session.active().unwrap().doc.layer(red).unwrap().opacity, 0.85);
    follow_edits(&mut app);
    assert!(frame.read(&mut app, "restored") == shown, "restoring opacity restores the placed frame");
    // Change an upper adjustment without following it first: the stale
    // revision must not leave an outdated destination stack in the picture.
    let synced = app.transform_preview.as_ref().unwrap().follow.as_ref().unwrap().revision;
    app.run("layer.setProps", json!({"layer": gid.0, "opacity": 0.31})).unwrap();
    assert!(app.session.active().unwrap().revision > synced);
    assert_eq!(app.transform_preview.as_ref().unwrap().follow.as_ref().unwrap().revision, synced);
    let stale = frame.read(&mut app, "upper");
    assert!(stale == fresh_at(&app, 1.), "unsynced upper edit matches a fresh session");
    assert!(stale != shown, "the upper edit changes the picture");
    // Leave and re-enter the same box position from the original state.
    box_events(&mut app, 2, &[initial]);
    settle(&mut app);
    end_if_left(&mut app);
    follow_edits(&mut app);
    assert_eq!(quad_of(open(&app)), corners([0., 0., 29., 37.]));
    assert!(frame.read(&mut app, "return") == fresh_at(&app, 0.), "return matches a fresh session");
    box_events(&mut app, 3, &[initial.moved(Vec2::new(1., 0.))]);
    settle(&mut app);
    end_if_left(&mut app);
    follow_edits(&mut app);
    assert_eq!(quad_of(open(&app)), corners([1., 0., 30., 37.]));
    assert!(frame.read(&mut app, "again") == fresh_at(&app, 1.), "re-entry matches a fresh session");
}

/// The colour texture actually bound to the mesh, rather than the L0.
fn mesh_image(app: &PhotocraftApp) -> Arc<egui::ColorImage> {
    app.transform_preview.as_ref().unwrap().clip.as_ref().unwrap().mesh_texture().unwrap().level_image(0).unwrap().0
}

/// One normal main-canvas pass. Preparation passes only maintain the uploads
/// and frees; a sampled pass tessellates the pass's own shapes and reads the
/// pixels of the one non-transparent 29×37 transform texture they bind.
fn canvas_tick(ctx: &egui::Context, app: &mut PhotocraftApp, frame: &mut Submitted, sample: bool) -> Option<Vec<[u8; 4]>> {
    let mut pass =
        ctx.run_ui(egui::RawInput { screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1000., 700.))), ..Default::default() }, |ui| {
            egui::CentralPanel::default().show(ui, |ui| crate::canvas::testing::document_area(app, ui));
        });
    frame.upload(&pass);
    let freed = pass.textures_delta.free.clone();
    pass.textures_delta.clear();
    let out = sample.then(|| {
        let draws = ctx.tessellate(pass.shapes, pass.pixels_per_point);
        let mut bound = None;
        for draw in &draws {
            let egui::epaint::Primitive::Mesh(mesh) = &draw.primitive else { continue };
            let Some(image) = frame.0.get(&mesh.texture_id) else { continue };
            if image.size != [29, 37] || image.pixels.iter().all(|p| p.a() == 0) {
                continue;
            }
            assert!(bound.is_none(), "one bound transform texture");
            bound = Some((mesh, image, &draw.clip_rect));
        }
        let (mesh, image, clip) = bound.expect("a bound transform texture");
        assert!(!mesh.indices.is_empty());
        let mut uv = egui::Rect::NOTHING;
        let mut pos = egui::Rect::NOTHING;
        for &i in &mesh.indices {
            let v = mesh.vertices[i as usize];
            assert_eq!(v.color.to_array(), [255; 4]);
            uv.extend_with(v.uv);
            pos.extend_with(v.pos);
        }
        assert_eq!(uv, egui::Rect::from_min_max(egui::Pos2::ZERO, egui::pos2(1., 1.)));
        let zoom = app.ui.views[0].zoom;
        let left_top = pos.min;
        for &i in &mesh.indices {
            let v = mesh.vertices[i as usize];
            let at = left_top + egui::vec2(v.uv.x * 29., v.uv.y * 37.) * zoom;
            assert!((v.pos - at).length() < 0.01);
        }
        assert!(clip.contains_rect(egui::Rect::from_min_size(left_top, egui::vec2(29., 37.) * zoom)));
        image.pixels.iter().map(|c| c.to_array()).collect::<Vec<_>>()
    });
    for id in freed {
        frame.0.remove(&id);
    }
    out
}

/// Each group opens the same document, hides the group, styles the base and
/// enters an unedited Warp. Only the control group follows the disable edit.
fn disabled_mask_session(
    d: Document,
    red: LayerId,
    group: LayerId,
    sync: bool,
) -> (Box<PhotocraftApp>, Submitted, egui::Context, Arc<egui::ColorImage>, Arc<egui::ColorImage>) {
    let mut app = select_red(d, red);
    app.ui.tool = Tool::Move;
    app.ui.extras.rulers = false;
    let ctx = app.ctx().clone();
    PhotocraftApp::setup_context(&ctx, Default::default());
    let mut frame = Submitted::default();
    for _ in 0..4 {
        canvas_tick(&ctx, &mut app, &mut frame, false);
    }
    assert_eq!(app.ui.views.len(), 1);
    let v = &mut app.ui.views[0];
    v.zoom = 1.;
    v.center = [14.5, 18.5];
    v.clear_pending();
    canvas_tick(&ctx, &mut app, &mut frame, false);
    crate::menus::invoke(&mut app, &ctx, "edit.freeTransform", json!({})).unwrap();
    canvas_tick(&ctx, &mut app, &mut frame, false);
    edit_above_red(&mut app, red, json!({"layer": group.0, "visible": false}));
    canvas_tick(&ctx, &mut app, &mut frame, false);
    edit_red_command(&mut app, red, "layer.layerStyle.stroke", json!({"layer": red.0, "position": "outside", "size": 3, "color": "#00ff00"}));
    canvas_tick(&ctx, &mut app, &mut frame, false);
    crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
    canvas_tick(&ctx, &mut app, &mut frame, false);
    let stable = canvas_tick(&ctx, &mut app, &mut frame, true).unwrap();
    let live = app.session.active().unwrap().doc.layer(red).unwrap();
    assert!(live.vector_mask.as_ref().unwrap().enabled && live.vector_mask.as_ref().unwrap().linked);
    let p = live.mask.as_ref().unwrap();
    assert!(p.enabled && !p.linked && p.surface.sample_channel(23, 18, 0) == 1.);
    assert_eq!(stable[18 * 29 + 23][3], 0, "the linked half mask hides (23,18) before disable");
    let before_l0 = moving_image(&app);
    let before_mesh = mesh_image(&app);
    let prior = app.session.active().unwrap().revision;
    app.run("layer.vectorMask.edit", json!({"layer": red.0, "enabled": false})).unwrap();
    assert_ne!(app.session.active().unwrap().revision, prior);
    assert!(!app.session.active().unwrap().doc.layer(red).unwrap().vector_mask.as_ref().unwrap().enabled);
    if sync {
        end_if_left(&mut app);
        follow_edits(&mut app);
    }
    (app, frame, ctx, before_l0, before_mesh)
}

/// Compare the bound transform texture with the document and a freshly
/// followed control group at the same box position.
/// Count the differences of the bound texture against the document and
/// against the followed control separately; keep the alpha and visible-RGB
/// relations of the original judgement.
fn compare_bound(shown: &[[u8; 4]], expected: &[[u8; 4]], app: &PhotocraftApp, control: &PhotocraftApp) -> [usize; 4] {
    let direct = photocraft_compose::flatten(&app.session.active().unwrap().doc).to_rgba8();
    let doc = direct.pixels.as_chunks::<4>().0;
    let mut diff = [0usize; 4];
    for (a, b) in shown.iter().zip(doc) {
        let dst = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_array();
        diff[0] += usize::from(*a != dst);
        diff[2] += usize::from(a[3] != b[3]);
        diff[3] += usize::from(a[3] > 0 && b[3] > 0 && a[..3] != b[..3]);
    }
    assert_eq!(shown.len(), expected.len());
    diff[1] = shown.iter().zip(expected).filter(|(a, b)| a != b).count();
    let control_doc = photocraft_compose::flatten(&control.session.active().unwrap().doc).to_rgba8();
    let control_direct = control_doc.pixels.as_chunks::<4>().0;
    diff[1] += expected.iter().zip(control_direct).filter(|(a, b)| **a != Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_array()).count();
    eprintln!("AE-B at23={:?} doc23={:?} control23={:?} diff={diff:?}", shown[18 * 29 + 23], doc[18 * 29 + 23], expected[18 * 29 + 23]);
    diff
}

#[test]
fn a_disabled_vector_mask_rebuilds_the_first_warp_frame() {
    use photocraft_doc::{Path, Subpath, VectorMask};
    let (source, red, group) = fractional_window(false);
    let mut doc = (*source.session.active().unwrap().doc).clone();
    let path = Path::new(vec![Subpath::polygon(&[(0., 0.), (14.5, 0.), (14.5, 37.), (0., 37.)])]);
    doc.layer_mut(red).unwrap().vector_mask = Some(VectorMask::new(path));
    let mut setup = select_red(doc, red);
    setup.run("layer.layerMask.revealAll", json!({"layer": red.0})).unwrap();
    setup.run("layer.layerMask.linked", json!({"layer": red.0, "linked": false})).unwrap();
    let d = (*setup.session.active().unwrap().doc).clone();
    let (mut app, mut frame, ctx, before_l0, before_mesh) = disabled_mask_session(d.clone(), red, group, false);
    let (mut control, mut control_frame, control_ctx, _, _) = disabled_mask_session(d, red, group, true);
    let tx = open(&app).id;
    assert!(app.transform_preview.as_ref().unwrap().follow.as_ref().unwrap().revision != app.session.active().unwrap().revision);
    assert_eq!(control.transform_preview.as_ref().unwrap().follow.as_ref().unwrap().revision, control.session.active().unwrap().revision);
    let mut failures = Vec::new();
    let mut first_l0 = None;
    let mut first_mesh = None;
    for (i, zoom) in [1., 1., 1., 0.5, 1.].into_iter().enumerate() {
        assert_eq!(app.ui.views[0].zoom, zoom);
        assert_eq!(control.ui.views[0].zoom, zoom);
        let a = &mut app;
        a.ui.views[0].center = [14.5, 18.5];
        a.ui.views[0].clear_pending();
        let shown = canvas_tick(&ctx, a, &mut frame, true).unwrap();
        let c = &mut control;
        c.ui.views[0].center = [14.5, 18.5];
        c.ui.views[0].clear_pending();
        let expected = canvas_tick(&control_ctx, c, &mut control_frame, true).unwrap();
        assert_eq!(open(a).id, tx);
        if i == 0 {
            first_l0 = Some(moving_image(a));
            first_mesh = Some(mesh_image(a));
        } else if i < 3 {
            assert!(Arc::ptr_eq(first_l0.as_ref().unwrap(), &moving_image(a)));
            assert!(Arc::ptr_eq(first_mesh.as_ref().unwrap(), &mesh_image(a)));
        }
        let diff = compare_bound(&shown, &expected, a, c);
        if diff != [0; 4] {
            failures.push((i, diff));
        }
        if i == 2 {
            app.ui.views[0].zoom = 0.5;
            control.ui.views[0].zoom = 0.5;
        } else if i == 3 {
            app.ui.views[0].zoom = 1.;
            control.ui.views[0].zoom = 1.;
        }
    }
    assert!(!Arc::ptr_eq(&before_l0, first_l0.as_ref().unwrap()));
    assert!(!Arc::ptr_eq(&before_mesh, first_mesh.as_ref().unwrap()));
    assert!(failures.is_empty(), "{failures:?}");
}

/// Both sides of the shadow are counted separately over the whole frame;
/// the aggregate is the only pass/fail judgement.
fn shadow_difference(shown: &[[u8; 4]], doc: &[[u8; 4]]) -> [usize; 4] {
    assert_eq!(shown.len(), doc.len());
    let mut diff = [0usize; 4];
    for (i, (a, b)) in shown.iter().zip(doc).enumerate() {
        let dst = Color32::from_rgba_unmultiplied(b[0], b[1], b[2], b[3]).to_array();
        if *a != dst {
            diff[0] += 1;
            diff[if i % 29 < 14 { 1 } else { 2 }] += 1;
        }
        diff[3] += usize::from(a[3] != b[3]);
    }
    eprintln!("at8={:?} at20={:?} doc8={:?} doc20={:?} diff={diff:?}", shown[18 * 29 + 8], shown[18 * 29 + 20], doc[18 * 29 + 8], doc[18 * 29 + 20]);
    diff
}

/// An independent session from the unsubmitted document, replaying the
/// same-position commands up to `phase` ("rotated", "warp", "back").
/// Before the commit its quad and warp must match the main session's; the
/// commit closes the box and adds one history step, undo restores both the
/// history length and the pixels.
fn committed_at(d: &Document, red: LayerId, phase: &str, quad: [[f64; 2]; 4], warp: Option<&photocraft_geom::warp::Warp>) -> Vec<[u8; 4]> {
    let mut app = transform_red(d.clone(), red);
    let ctx = app.ctx().clone();
    PhotocraftApp::setup_context(&ctx, Default::default());
    crate::menus::invoke(&mut app, &ctx, "edit.transform.rotate180", json!({})).unwrap();
    if matches!(phase, "warp" | "back") {
        crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
    }
    if phase == "back" {
        super::begin::leave_warp(&mut app);
    }
    end_if_left(&mut app);
    follow_edits(&mut app);
    let t = open(&app);
    assert_eq!(quad_of(t), quad);
    assert_eq!(t.session.warp().map(|w| &w.warp), warp);
    let before = app.session.active().unwrap().doc.clone();
    let pixels = photocraft_compose::flatten(&before).to_rgba8().pixels;
    let history = app.session.active().unwrap().history.past_len();
    commit(&mut app);
    assert!(app.ui.transform.is_none());
    let st = app.session.active().unwrap();
    assert_eq!(st.history.past_len(), history + 1);
    let after = photocraft_compose::flatten(&st.doc).to_rgba8();
    app.run("edit.undo", json!({})).unwrap();
    let st = app.session.active().unwrap();
    assert_eq!(st.history.past_len(), history);
    assert_eq!(photocraft_compose::flatten(&st.doc).to_rgba8().pixels, pixels);
    after.pixels.as_chunks::<4>().0.to_vec()
}

#[test]
fn a_half_turn_shadow_keeps_both_sides() {
    use photocraft_geom::Rect;
    let (source, red, group) = fractional_window(false);
    let mut d = (*source.session.active().unwrap().doc).clone();
    let surf = d.layer_mut(red).unwrap().surface_mut().unwrap();
    surf.fill_rect(Rect::new(0, 0, 29, 37), &[0.; 4]);
    surf.fill_rect(Rect::new(0, 0, 29, 1), &[1., 0., 0., 1.]);
    surf.fill_rect(Rect::new(0, 36, 29, 37), &[1., 0., 0., 1.]);
    surf.fill_rect(Rect::new(12, 0, 17, 37), &[1., 0., 0., 1.]);
    let mut setup = select_red(d, red);
    setup.run("layer.layerMask.revealAll", json!({"layer": red.0})).unwrap();
    setup.run("layer.layerMask.linked", json!({"layer": red.0, "linked": false})).unwrap();
    let mut app = transform_red((*setup.session.active().unwrap().doc).clone(), red);
    let ctx = app.ctx().clone();
    PhotocraftApp::setup_context(&ctx, Default::default());
    let mut frame = Submitted::default();
    let tx = open(&app).id;
    assert_eq!(quad_of(open(&app)), corners([0., 0., 29., 37.]));
    assert!(open(&app).session.warp().is_none());
    frame.read(&mut app, "box");
    let base = setup.session.active().unwrap().doc.layer(red).unwrap().mask.as_ref().unwrap();
    assert!(base.enabled && !base.linked && base.surface.sample_channel(8, 18, 0) == 1.);
    assert_eq!(setup.session.active().unwrap().doc.layer(group).unwrap().opacity, 0.26);
    edit_above_red(&mut app, red, json!({"layer": group.0, "visible": false}));
    frame.read(&mut app, "hide");
    edit_red_command(
        &mut app,
        red,
        "layer.layerStyle.dropShadow",
        json!({"layer": red.0, "blend": "normal", "useGlobalLight": false, "angle": 180, "distance": 6, "size": 0, "spread": 0, "opacity": 100, "color": "#000000"}),
    );
    let box_shown = frame.read(&mut app, "shadow");
    let live = app.session.active().unwrap();
    assert!(photocraft_compose::effects::has_effects(live.doc.layer(red).unwrap()));
    assert!(!live.doc.layer(group).unwrap().visible);
    assert_eq!(live.selected_layers(), &[red]);
    assert_eq!(open(&app).id, tx);
    let d = (*live.doc).clone();
    let rev = live.revision;
    let mut failures = Vec::new();
    let box_doc = photocraft_compose::flatten(&d).to_rgba8().pixels.as_chunks::<4>().0.to_vec();
    let diff = shadow_difference(&box_shown, &box_doc);
    if diff != [0; 4] {
        failures.push(("box", diff));
    }
    crate::menus::invoke(&mut app, &ctx, "edit.transform.rotate180", json!({})).unwrap();
    end_if_left(&mut app);
    follow_edits(&mut app);
    let rotated = quad_of(open(&app));
    let half_turn = [[29., 37.], [0., 37.], [0., 0.], [29., 0.]];
    let tol = 16. * f64::EPSILON * 37.;
    for (corner, want) in rotated.iter().zip(half_turn) {
        assert!((corner[0] - want[0]).abs() <= tol && (corner[1] - want[1]).abs() <= tol);
    }
    assert!(open(&app).session.warp().is_none());
    assert_eq!(app.session.active().unwrap().revision, rev);
    let rotated_doc = committed_at(&d, red, "rotated", rotated, None);
    let diff = shadow_difference(&frame.read(&mut app, "rotated"), &rotated_doc);
    if diff != [0; 4] {
        failures.push(("rotated", diff));
    }
    crate::menus::invoke(&mut app, &ctx, "edit.transform.warp", json!({})).unwrap();
    end_if_left(&mut app);
    follow_edits(&mut app);
    let t = open(&app);
    assert_eq!(t.id, tx);
    assert_eq!(app.session.active().unwrap().selected_layers(), &[red]);
    assert_eq!(app.session.active().unwrap().revision, rev);
    let w = t.session.warp().unwrap();
    assert_eq!(w.warp, super::begin::box_warp(rect_of(t), quad_of(t)));
    let entry = warp_mesh(&app);
    let warp_doc = committed_at(&d, red, "warp", rotated, Some(&w.warp));
    let shown = frame.read(&mut app, "warp");
    assert_eq!(warp_mesh(&app).points, entry.points);
    let builds = app.transform_preview.as_ref().unwrap().styled.as_ref().unwrap().builds();
    let diff = shadow_difference(&shown, &warp_doc);
    if diff != [0; 4] {
        failures.push(("warp", diff));
    }
    let hot = frame.read(&mut app, "hot");
    assert_eq!(warp_mesh(&app).points, entry.points);
    assert_eq!(app.transform_preview.as_ref().unwrap().styled.as_ref().unwrap().builds(), builds);
    let diff = shadow_difference(&hot, &warp_doc);
    if diff != [0; 4] {
        failures.push(("hot", diff));
    }
    super::begin::leave_warp(&mut app);
    end_if_left(&mut app);
    follow_edits(&mut app);
    let t = open(&app);
    assert_eq!(t.id, tx);
    assert!(t.session.warp().is_none());
    assert_eq!(quad_of(t), rotated);
    let back_doc = committed_at(&d, red, "back", rotated, None);
    let diff = shadow_difference(&frame.read(&mut app, "back"), &back_doc);
    if diff != [0; 4] {
        failures.push(("back", diff));
    }
    assert!(app.ui.transform.is_some(), "the main session never commits");
    assert!(failures.is_empty(), "{failures:?}");
}
