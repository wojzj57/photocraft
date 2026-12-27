//! C61 regression: the nominal RGB8 outside-stroke export box must not hide a
//! faint child pixel or a real drop-shadow tail. Ported from F with only the
//! helpers U's export_dialog.rs provides.

use std::cell::RefCell;
use std::rc::Rc;
use std::sync::Arc;

use photocraft_codecs::ChannelLayout;
use photocraft_doc::{Layer, LayerContent, LayerId};
use photocraft_geom::Rect;
use serde_json::{Map, Value, json};

use super::{effective_source_profile, source_document, write_export};
use crate::{PhotocraftApp, Services};
use craft::host::ScriptedFiles;

type Written = Rc<RefCell<Vec<(String, Vec<u8>)>>>;

/// An app with one document that really encodes, whose writer hands the bytes back to the test:
/// what the layer export paths produce can then be read without touching the disc. Its file
/// dialogs stay open until the test answers them.
fn app(width: u32, height: u32) -> (Box<PhotocraftApp>, Written, Arc<ScriptedFiles>) {
    let written = Written::default();
    let w = written.clone();
    let files = Arc::new(ScriptedFiles::held());
    let services = Services {
        files: Some(files.clone()),
        export: Some(Box::new(|doc, path, s| {
            let out = photocraft_io::export(doc, path, &s.io_options()).map_err(|e| e.to_string())?;
            Ok((out.bytes, out.warnings))
        })),
        write: Some(Box::new(move |path: &str, bytes: &[u8]| {
            w.borrow_mut().push((path.to_string(), bytes.to_vec()));
            Ok(())
        })),
        ..Default::default()
    };
    let mut app = PhotocraftApp::new(photocraft_engine::Session::new(), services);
    app.run("file.new", json!({"width": width, "height": height})).unwrap();
    (app, written, files)
}

/// The active layer, as the commands name it.
fn active(app: &PhotocraftApp) -> u64 {
    app.session.active().unwrap().active_layer.unwrap().0
}

/// A new layer, filled with `color` over `rect` (the whole layer when `rect` is `None`).
fn painted(app: &mut PhotocraftApp, name: &str, color: &str, rect: Option<(i32, i32, i32, i32)>) -> u64 {
    app.run("layer.new.layer", json!({"name": name})).unwrap();
    if let Some((x, y, width, height)) = rect {
        app.run("select.rect", json!({"x": x, "y": y, "width": width, "height": height})).unwrap();
    }
    app.run("edit.fill", json!({"color": color})).unwrap();
    if rect.is_some() {
        app.run("select.deselect", json!({})).unwrap();
    }
    active(app)
}

/// The Export As dialog's PNG fields, for one layer, several layers, or the whole document.
fn fields(layer: Option<u64>) -> Map<String, Value> {
    let mut f = Map::new();
    f.insert("format".into(), json!("png"));
    f.insert("scale".into(), json!(100));
    if let Some(layer) = layer {
        f.insert("__layer".into(), json!(layer));
    }
    f
}

/// What Export As writes for these fields, past the destination prompt.
fn export_as(app: &mut PhotocraftApp, written: &Written, f: &Map<String, Value>) -> Vec<u8> {
    let doc = source_document(app, f).unwrap();
    let profile = effective_source_profile(app, &doc);
    written.borrow_mut().clear();
    write_export(app, &doc, f, "layer.png", &profile).unwrap();
    written.borrow()[0].1.clone()
}

/// The user answers the file dialog that is open.
fn png(bytes: &[u8]) -> (u32, u32, ChannelLayout, Vec<u8>) {
    let img = photocraft_codecs::decode(bytes).unwrap();
    let (w, h) = img.dimensions();
    (w, h, img.layout(), img.data().to_vec())
}

/// The pixel of a decoded 8-bit PNG at `x`,`y`.
fn px(data: &[u8], w: u32, channels: usize, x: u32, y: u32) -> Vec<u8> {
    let at = (y * w + x) as usize * channels;
    data[at..at + channels].to_vec()
}

/// The nominal exterior bound must not hide a real pixel beyond the declared width: another
/// child's faint 1/255 edge still counts in the exported group's bounds. The stroked leaf's
/// nominal box is [11,45) × [11,45); the faint child sits at (49,16), four pixels past it.
#[test]
fn a_faint_child_pixel_beyond_the_stroked_box_is_exported() {
    let (mut app, written, _open) = app(60, 60);
    let layer = painted(&mut app, "Square", "#000000", Some((16, 16, 24, 24)));
    app.run("layer.layerStyle.stroke", json!({"layer": layer, "size": 5, "position": "outside", "color": "#000000"})).unwrap();
    painted(&mut app, "Faint", "#ff0000", Some((49, 16, 1, 1)));
    app.run("layer.setProps", json!({"layer": active(&app), "opacity": 1.0 / 255.0})).unwrap();
    app.run("select.allLayers", json!({})).unwrap();
    app.run("layer.new.groupFromLayers", json!({"name": "Framed"})).unwrap();
    let group = active(&app);
    let (w, h, _layout, data) = png(&export_as(&mut app, &written, &fields(Some(group))));
    assert_eq!((w, h), (39, 34), "the union reaches x49 and keeps the 34-row stroke box");
    // The exported origin is (11,11), so the child is the red pixel at (38,5): the farthest
    // column, well past both the nominal box and the byte-window tail at its edge.
    assert_eq!(px(&data, w, 4, 38, 5), vec![255, 0, 0, 1], "the faint red child keeps alpha 1 and its colour");
    assert!(data.as_chunks::<4>().0.iter().filter(|p| p[3] > 0).any(|p| p[0] == 255 && p[1] == 0), "the red child is in the exported image");
}

/// A real drop-shadow tail past the layer is not a byte-window artefact: the nominal constraint
/// excludes every shadow stack, so the measured export keeps the whole tail.
#[test]
fn a_shadow_tail_beyond_the_stroke_width_is_exported() {
    let (mut app, written, _open) = app(60, 60);
    let layer = painted(&mut app, "Square", "#000000", Some((16, 16, 24, 24)));
    app.run("layer.layerStyle.stroke", json!({"layer": layer, "size": 5, "position": "outside", "color": "#000000"})).unwrap();
    app.run("layer.layerStyle.dropShadow", json!({"layer": layer, "add": true, "distance": 8, "size": 6, "angle": 0, "useGlobalLight": false})).unwrap();
    let (w, h, _layout, data) = png(&export_as(&mut app, &written, &fields(Some(layer))));
    assert!(w > 36, "the shadow reaches further than the widest 36-column byte stroke: {w}");
    // Angle 0 with the global light off casts left (`-cos(0) * distance`), so the tail is in
    // the columns before the rightmost 36 the stroke and its byte tail could occupy: not merely
    // a nonzero pixel somewhere in the export.
    assert!((0..h).any(|y| (0..w - 36).any(|x| px(&data, w, 4, x, y)[3] > 0)), "the shadow really paints left of the nominal stroke box");
    assert!(data.as_chunks::<4>().0.iter().any(|p| p[3] > 0), "the shadow's pixels are in the exported image");
}

/// One hard-edged 6x5 raster child at (16,18)-(22,23) inside an artboard
/// (10,12)-(34,32), built through the registered artboard command so the
/// parent/child relation and board background are the real ones.
fn artboard_with_child(background: &str) -> (Box<PhotocraftApp>, Written, Arc<ScriptedFiles>, u64) {
    let (mut app, written, open) = app(60, 60);
    let r = app.run("layer.new.artboard", json!({"rect": [10, 12, 24, 20], "name": "Board", "background": background})).unwrap();
    let board = r["layer"].as_u64().unwrap();
    app.session
        .edit("pc246 board child", |doc, active| {
            let b = doc.layer_mut(LayerId(board)).unwrap();
            let LayerContent::Group(g) = &mut b.content else { return Err(photocraft_engine::EngineError::Other("a board".into())) };
            let mut child = Layer::raster("Ink", photocraft_doc::PixelFormat::RGBA8);
            let rect = Rect::new(16, 18, 22, 23);
            let mut pix = Vec::new();
            for _ in 0..rect.width() * rect.height() {
                pix.extend_from_slice(&[1.0, 0.0, 0.0, 1.0]);
            }
            child.surface_mut().unwrap().write_region(rect, &pix);
            g.children.push(child);
            *active = Some(LayerId(board));
            Ok(())
        })
        .unwrap();
    (app, written, open, board)
}

/// The original full-canvas alpha scan of the exact export object: U's
/// `export_base` normalization on a clone of the same document, rendered over
/// the whole canvas by `photocraft_compose::render`. No `export_bounds`.
fn scan(app: &PhotocraftApp, id: u64) -> (Rect, Vec<(i32, i32, [f32; 4])>) {
    let d = app.session.active().unwrap().doc.clone();
    let mut base = d.layer(LayerId(id)).unwrap().clone();
    base.visible = true;
    base.blend = if base.is_group() { photocraft_doc::BlendMode::PassThrough } else { photocraft_doc::BlendMode::Normal };
    base.clipped = false;
    let mut tmp = (*d).clone();
    tmp.layers = vec![base].into();
    tmp.selection = None;
    let canvas = d.bounds();
    let buf = photocraft_compose::render(&tmp, canvas);
    let w = canvas.width() as usize;
    let mut b = Rect::EMPTY;
    let mut painted = Vec::new();
    for (i, q) in buf.px.iter().enumerate() {
        if q[3] > 0.0 {
            let (x, y) = (canvas.x0 + (i % w) as i32, canvas.y0 + (i / w) as i32);
            b = b.union(&Rect::new(x, y, x + 1, y + 1));
            painted.push((x, y, *q));
        }
    }
    (b, painted)
}

/// Compare the exported PNG, pixel for pixel at real document coordinates, with
/// the original full-canvas scan of the same object. The origin comes from that
/// scan's own non-transparent extent, never from a search for the best offset.
fn check_against_scan(app: &mut PhotocraftApp, written: &Written, id: u64, label: &str) {
    let (gw, gh, layout, data) = png(&export_as(app, written, &fields(Some(id))));
    let n = layout.channels();
    assert!(matches!(layout, ChannelLayout::Rgba | ChannelLayout::Rgb), "{label}: comparable RGB(A) layout, got {layout:?}");
    let src = source_document(app, &fields(Some(id))).unwrap();
    assert_eq!((gw, gh), (src.size.width, src.size.height), "{label}: PNG dimensions equal the exported document");
    let (want, painted) = scan(app, id);
    assert!(!want.is_empty(), "{label}: the reference has a distinguishable non-transparent edge");
    assert_eq!((src.size.width, src.size.height), (want.width(), want.height()), "{label}: exported size equals the real painted extent");
    let origin = (want.x0, want.y0);
    let at = |x: i32, y: i32| -> Vec<u8> { px(&data, gw, n, (x - origin.0) as u32, (y - origin.1) as u32) };
    let mut got = Rect::EMPTY;
    for y in 0..gh as i32 {
        for x in 0..gw as i32 {
            let (dx, dy) = (origin.0 + x, origin.1 + y);
            if (n == 4 && at(dx, dy)[3] > 0) || n == 3 {
                got = got.union(&Rect::new(dx, dy, dx + 1, dy + 1));
            }
        }
    }
    assert_eq!((got.x0, got.y0, got.x1, got.y1), (want.x0, want.y0, want.x1, want.y1), "{label}: non-transparent range in document coordinates");
    for (x, y, q) in &painted {
        let p = at(*x, *y);
        let a = if n == 4 { p[3] } else { 255 };
        assert!(a > 0, "{label}: painted pixel {x},{y} lost to clipping");
        let want8: Vec<u8> = q.iter().map(|v| (v.clamp(0.0, 1.0) * 255.0 + 0.5) as u8).collect();
        let got8: Vec<u8> = if n == 4 { p } else { vec![p[0], p[1], p[2], 255] };
        assert_eq!(got8, want8, "{label}: painted pixel {x},{y} changed colour or alpha");
    }
}

/// A white artboard paints its own opaque background across the whole board.
/// The group's child union cannot trim that background away.
#[test]
fn a_white_artboard_export_keeps_its_board_background() {
    let (mut app, written, _open, board) = artboard_with_child("white");
    let (want, painted) = scan(&app, board);
    assert_eq!((want.x0, want.y0, want.x1, want.y1), (10, 12, 34, 32), "the board's own white background is the real painted extent");
    assert_eq!(painted.len(), 480, "the white background paints every board pixel");
    check_against_scan(&mut app, &written, board, "white artboard");
    let (w, h, layout, data) = png(&export_as(&mut app, &written, &fields(Some(board))));
    assert_eq!((w, h), (24, 20), "the board's full background is exported");
    let n = layout.channels();
    assert!(matches!(layout, ChannelLayout::Rgba | ChannelLayout::Rgb), "a comparable RGB(A) layout, got {layout:?}");
    for y in 0..h {
        for x in 0..w {
            let ink = (16..22).contains(&(x + 10)) && (18..23).contains(&(y + 12));
            let p = px(&data, w, n, x, y);
            let want = if ink { vec![255, 0, 0] } else { vec![255, 255, 255] };
            assert_eq!(&p[..3], want, "pixel {x},{y}");
            if n == 4 {
                assert_eq!(p[3], 255, "pixel {x},{y} is opaque");
            }
        }
    }
}

/// An artboard with an opaque custom-colour background also paints the whole
/// board; the board's tint must survive around the child's hard edge.
#[test]
fn a_coloured_artboard_export_keeps_its_own_background() {
    let (mut app, written, _open, board) = artboard_with_child("custom");
    app.run("layer.artboard.set", json!({"layer": board, "background": "custom", "color": "#0080ff"})).unwrap();
    let (want, painted) = scan(&app, board);
    assert_eq!((want.x0, want.y0, want.x1, want.y1), (10, 12, 34, 32), "the custom board background is the real painted extent");
    assert_eq!(painted.len(), 480, "the coloured background paints every board pixel");
    check_against_scan(&mut app, &written, board, "coloured artboard");
    let (w, h, layout, data) = png(&export_as(&mut app, &written, &fields(Some(board))));
    assert_eq!((w, h), (24, 20), "the board's full coloured background is exported");
    let n = layout.channels();
    for y in 0..h {
        for x in 0..w {
            let ink = (16..22).contains(&(x + 10)) && (18..23).contains(&(y + 12));
            let p = px(&data, w, n, x, y);
            assert_eq!(&p[..3], if ink { &[255, 0, 0] } else { &[0, 128, 255] }, "pixel {x},{y}");
            if n == 4 {
                assert_eq!(p[3], 255, "pixel {x},{y} is opaque");
            }
        }
    }
}

/// Negative control: a plain (non-artboard) group is still trimmed to its
/// children. The artboard guard must not widen ordinary groups.
#[test]
fn an_ordinary_group_is_still_trimmed_to_its_children() {
    let (mut app, written, _open) = app(60, 60);
    let ink = painted(&mut app, "Ink", "#ff0000", Some((16, 18, 6, 5)));
    app.run("select.allLayers", json!({})).unwrap();
    app.run("layer.new.groupFromLayers", json!({"name": "Plain"})).unwrap();
    let group = active(&app);
    let (want, painted) = scan(&app, group);
    assert_eq!((want.x0, want.y0, want.x1, want.y1), (16, 18, 22, 23), "the plain group paints only the child");
    assert_eq!(painted.len(), 30);
    check_against_scan(&mut app, &written, group, "plain group");
    let (w, h, _layout, _data) = png(&export_as(&mut app, &written, &fields(Some(group))));
    assert_eq!((w, h), (6, 5), "the ordinary group keeps its trimmed box");
    // The child really is under the group, not a loose layer that was exported alone.
    let d = app.session.active().unwrap().doc.clone();
    assert!(d.path_of(LayerId(ink)).is_some_and(|p| p.len() == 2), "the painted layer is a child of the group");
}

/// Negative control: an artboard nested inside a plain group still keeps its
/// own board background. The group's child union must not descend into a board.
#[test]
fn a_nested_artboard_keeps_its_background_inside_a_group() {
    let (mut app, written, _open, board) = artboard_with_child("white");
    app.session
        .edit("pc246 wrap board", |doc, active| {
            let b = doc.remove(LayerId(board)).unwrap();
            let mut outer = Layer::group("Outer", vec![b]);
            outer.blend = photocraft_doc::BlendMode::PassThrough;
            let gid = doc.insert_above(None, outer);
            *active = Some(gid);
            Ok(gid)
        })
        .unwrap();
    let outer = active(&app);
    check_against_scan(&mut app, &written, outer, "nested artboard");
    let (w, h, _layout, _data) = png(&export_as(&mut app, &written, &fields(Some(outer))));
    assert_eq!((w, h), (24, 20), "the nested board's own background is kept");
}

/// Negative control: an adjustment layer clipped to the group's child has its
/// own bounds semantics; neither the child's nor the board's edge is invented.
#[test]
fn an_artboard_with_a_clipped_adjustment_keeps_its_background() {
    let (mut app, written, _open, board) = artboard_with_child("white");
    app.session
        .edit("pc246 clipped adjustment", |doc, _| {
            let b = doc.layer_mut(LayerId(board)).unwrap();
            let LayerContent::Group(g) = &mut b.content else { return Err(photocraft_engine::EngineError::Other("a board".into())) };
            let mut adj = Layer::new("Invert", LayerContent::Adjustment(photocraft_doc::Adjustment::Invert));
            adj.clipped = true;
            g.children.push(adj);
            Ok(())
        })
        .unwrap();
    check_against_scan(&mut app, &written, board, "artboard with clipped adjustment");
    let (w, h, layout, data) = png(&export_as(&mut app, &written, &fields(Some(board))));
    assert_eq!((w, h), (24, 20), "the board's full background survives");
    let n = layout.channels();
    // The same object's full-canvas scan is the authority: the board paints 450
    // white pixels and 30 cyan ones (the child inverted by its clipped
    // adjustment); the adjustment does not reach the board's own background.
    let (want, painted) = scan(&app, board);
    assert_eq!((want.x0, want.y0, want.x1, want.y1), (10, 12, 34, 32));
    assert_eq!(painted.iter().filter(|(_, _, q)| q[0] > 0.9 && q[1] > 0.9 && q[2] > 0.9).count(), 450, "450 white board-background pixels");
    assert_eq!(painted.iter().filter(|(_, _, q)| q[0] < 0.1 && q[1] > 0.9 && q[2] > 0.9).count(), 30, "30 cyan child pixels");
    let d = app.session.active().unwrap().doc.clone();
    let Some(children) = d.layer(LayerId(board)).and_then(Layer::children) else { return };
    let adj = children.last().unwrap();
    assert!(adj.clipped && matches!(adj.content, LayerContent::Adjustment(_)), "the adjustment is really clipped to the child above it");
    assert_eq!(d.path_of(adj.id).unwrap().len(), 2, "the adjustment is a child of the artboard");
    for y in 0..h {
        for x in 0..w {
            let ink = (16..22).contains(&(x + 10)) && (18..23).contains(&(y + 12));
            let p = px(&data, w, n, x, y);
            assert_eq!(&p[..3], if ink { &[0, 255, 255] } else { &[255, 255, 255] }, "pixel {x},{y}");
            if n == 4 {
                assert_eq!(p[3], 255, "pixel {x},{y} is opaque");
            }
        }
    }
}

/// A transparent artboard paints only its child: the child union is then the
/// correct box, and the pixels around it must stay transparent, not a filled board.
#[test]
fn a_transparent_artboard_export_does_not_invent_a_background() {
    let (mut app, written, _open, board) = artboard_with_child("transparent");
    let (want, painted) = scan(&app, board);
    assert_eq!((want.x0, want.y0, want.x1, want.y1), (16, 18, 22, 23), "only the child paints");
    assert_eq!(painted.len(), 30, "the child's 6x5 hard edge paints 30 pixels");
    check_against_scan(&mut app, &written, board, "transparent artboard");
    let (w, h, layout, data) = png(&export_as(&mut app, &written, &fields(Some(board))));
    assert_eq!((w, h), (6, 5), "the transparent board is trimmed to the child");
    let n = layout.channels();
    for y in 0..h {
        for x in 0..w {
            let p = px(&data, w, n, x, y);
            assert_eq!(&p[..3], &[255, 0, 0], "pixel {x},{y} is the red child");
            if n == 4 {
                assert_eq!(p[3], 255, "pixel {x},{y} is opaque");
            }
        }
    }
}

/// Conservative-path reverse examples: an enabled mask, an inside stroke, a
/// fractional stroke width and a non-RGB8 document must all keep U's measured
/// composite bounds rather than the nominal outside-stroke or child-union box.
/// Each is checked against the same object's original full-canvas scan.
#[test]
fn conservative_export_branches_keep_the_measured_bounds() {
    // An enabled layer mask must not be narrowed by a child union or a nominal box.
    {
        let (mut app, written, _open) = app(60, 60);
        let ink = painted(&mut app, "Ink", "#ff0000", Some((16, 18, 6, 5)));
        app.run("layer.layerMask.revealAll", json!({})).unwrap();
        check_against_scan(&mut app, &written, ink, "enabled layer mask");
    }
    // Inside strokes paint within the content; the nominal outside box is not for them.
    {
        let (mut app, written, _open) = app(60, 60);
        let ink = painted(&mut app, "Ink", "#000000", Some((16, 16, 24, 24)));
        app.run("layer.layerStyle.stroke", json!({"layer": ink, "size": 5, "position": "inside"})).unwrap();
        check_against_scan(&mut app, &written, ink, "inside stroke");
    }
    // A fractional outside-stroke width is not an integer-width nominal box.
    {
        let (mut app, written, _open) = app(60, 60);
        let ink = painted(&mut app, "Ink", "#000000", Some((16, 16, 24, 24)));
        app.run("layer.layerStyle.stroke", json!({"layer": ink, "size": 5.5, "position": "outside"})).unwrap();
        check_against_scan(&mut app, &written, ink, "fractional outside stroke");
    }
    // A 16-bit document has no nominal RGB8 outside-stroke box at all: it keeps
    // the measured composite bounds (the 1/255 tail is a byte-window artefact).
    {
        let (mut app, written, _open) = app(60, 60);
        app.run("image.mode.bits16", json!({})).unwrap();
        let ink = painted(&mut app, "Ink", "#000000", Some((16, 16, 24, 24)));
        app.run("layer.layerStyle.stroke", json!({"layer": ink, "size": 5, "position": "outside"})).unwrap();
        let d = app.session.active().unwrap().doc.clone();
        assert_ne!(d.depth, photocraft_doc::SampleType::U8, "the document really left 8-bit depth");
        let (want, _) = scan(&app, ink);
        assert_eq!((want.x0, want.y0, want.x1, want.y1), (11, 11, 45, 45), "the 16-bit composite keeps its measured 34x34 bounds");
        let (w, h, layout, data) = png(&export_as(&mut app, &written, &fields(Some(ink))));
        assert_eq!((w, h), (34, 34), "no nominal RGB8 box for a 16-bit document");
        let n = layout.channels();
        // The child's black square and its black stroke are still in the export.
        assert!(data.chunks(n).any(|p| p[0] < 100 && p[1] < 100 && p[2] < 100), "the 16-bit stroke's black pixels are exported");
    }
}
/// An orphan clipped child (clipped=true with no unclipped base below it) is
/// still composited as a group of its own by the RGB8 byte policy. The group's
/// child-union bound must not skip it and report the layer empty.
#[test]
fn an_orphan_clipped_child_of_a_plain_group_is_exported() {
    let (mut app, written, _open) = app(60, 60);
    let r = app.run("layer.new.group", json!({"name": "Plain"})).unwrap();
    let group = r["layer"].as_u64().unwrap();
    app.session
        .edit("pc246 orphan clipped child", |doc, active| {
            let l = doc.layer_mut(LayerId(group)).unwrap();
            let LayerContent::Group(g) = &mut l.content else { return Err(photocraft_engine::EngineError::Other("a group".into())) };
            let mut child = Layer::raster("Dot", photocraft_doc::PixelFormat::RGBA8);
            let dot = Rect::new(20, 24, 21, 25);
            child.surface_mut().unwrap().write_region(dot, &[0.0, 0.5, 1.0, 1.0]);
            child.clipped = true;
            g.children.push(child);
            *active = Some(LayerId(group));
            Ok(())
        })
        .unwrap();
    // The child really is the only visible member, clipped, with no base below it.
    let d = app.session.active().unwrap().doc.clone();
    let children = d.layer(LayerId(group)).and_then(Layer::children).unwrap();
    assert_eq!(children.len(), 1, "the group has exactly one child");
    assert!(children[0].clipped && children[0].visible, "the child is a visible orphan clipped layer");
    assert_eq!(d.path_of(children[0].id).unwrap().len(), 2, "the child is inside the group");
    let (want, painted) = scan(&app, group);
    assert_eq!((want.x0, want.y0, want.x1, want.y1), (20, 24, 21, 25), "the dot is the real painted extent");
    assert_eq!(painted.len(), 1, "the dot paints exactly one pixel");
    check_against_scan(&mut app, &written, group, "orphan clipped child");
    let (w, h, layout, data) = png(&export_as(&mut app, &written, &fields(Some(group))));
    assert_eq!((w, h), (1, 1), "the 1x1 dot is exported");
    let n = layout.channels();
    assert_eq!(&px(&data, w, n, 0, 0)[..3], &[0, 128, 255], "the dot keeps its colour");
    if n == 4 {
        assert_eq!(px(&data, w, n, 0, 0)[3], 255, "the dot is opaque");
    }
}
/// A plain group whose children include a clipped layer on an adjustment base
/// (with and without a painted layer beneath it), a hidden base under a
/// clipped layer, and a low-opacity clipped layer: all keep the measured
/// composite bounds of the same object, compared pixel for pixel.
#[test]
fn clipped_group_children_keep_the_measured_bounds() {
    type ClippedCase = (&'static str, fn(&mut Vec<Layer>), bool);
    let base_cases: [ClippedCase; 4] = [
        (
            "adjustment base with a painted layer below",
            |v| {
                let mut painted = Layer::raster("Under", photocraft_doc::PixelFormat::RGBA8);
                painted.surface_mut().unwrap().fill_rect(Rect::new(18, 22, 26, 30), &[1.0, 0.0, 0.0, 1.0]);
                v.push(painted);
                v.push(Layer::new("Invert", LayerContent::Adjustment(photocraft_doc::Adjustment::Invert)));
            },
            true,
        ),
        (
            "orphan adjustment base above painted pixels",
            |v| {
                let mut painted = Layer::raster("Under", photocraft_doc::PixelFormat::RGBA8);
                painted.surface_mut().unwrap().fill_rect(Rect::new(18, 22, 26, 30), &[1.0, 0.0, 0.0, 1.0]);
                let mut adj = Layer::new("Orphan", LayerContent::Adjustment(photocraft_doc::Adjustment::Invert));
                adj.clipped = true;
                v.push(adj);
                v.push(painted);
            },
            false,
        ),
        (
            "hidden base",
            |v| {
                let mut hidden = Layer::raster("Hidden", photocraft_doc::PixelFormat::RGBA8);
                hidden.surface_mut().unwrap().fill_rect(Rect::new(18, 22, 26, 30), &[1.0, 0.0, 0.0, 1.0]);
                hidden.visible = false;
                let mut dot = Layer::raster("Dot", photocraft_doc::PixelFormat::RGBA8);
                dot.surface_mut().unwrap().write_region(Rect::new(20, 24, 21, 25), &[0.0, 0.5, 1.0, 1.0]);
                dot.clipped = true;
                v.push(hidden);
                v.push(dot);
            },
            false,
        ),
        (
            "low opacity clipped child",
            |v| {
                let mut base = Layer::raster("Base", photocraft_doc::PixelFormat::RGBA8);
                base.surface_mut().unwrap().fill_rect(Rect::new(18, 22, 26, 30), &[1.0, 0.0, 0.0, 1.0]);
                let mut dot = Layer::raster("Faint", photocraft_doc::PixelFormat::RGBA8);
                dot.surface_mut().unwrap().write_region(Rect::new(20, 24, 21, 25), &[0.0, 0.5, 1.0, 1.0]);
                dot.clipped = true;
                dot.opacity = 0.25;
                v.push(base);
                v.push(dot);
            },
            false,
        ),
    ];
    for (label, setup, has_lower) in base_cases {
        let (mut app, written, _open) = app(60, 60);
        let r = app.run("layer.new.group", json!({"name": "Plain"})).unwrap();
        let group = r["layer"].as_u64().unwrap();
        app.session
            .edit("pc246 clipped variants", |doc, active| {
                let l = doc.layer_mut(LayerId(group)).unwrap();
                let LayerContent::Group(g) = &mut l.content else { return Err(photocraft_engine::EngineError::Other("a group".into())) };
                setup(&mut g.children);
                if has_lower {
                    let mut dot = Layer::raster("Dot", photocraft_doc::PixelFormat::RGBA8);
                    dot.surface_mut().unwrap().write_region(Rect::new(20, 24, 21, 25), &[0.0, 0.5, 1.0, 1.0]);
                    dot.clipped = true;
                    g.children.push(dot);
                }
                *active = Some(LayerId(group));
                Ok(())
            })
            .unwrap();
        let d = app.session.active().unwrap().doc.clone();
        let children = d.layer(LayerId(group)).and_then(Layer::children).unwrap();
        assert!(children.iter().any(|c| c.clipped), "{label}: a clipped child is present");
        if label == "hidden base" {
            // A hidden base plus a layer clipped to it paints nothing: the export
            // rightly reports an empty layer rather than inventing a picture.
            let (want, painted) = scan(&app, group);
            assert!(want.is_empty() && painted.is_empty(), "the hidden-base group paints nothing");
            assert!(source_document(&app, &fields(Some(group))).is_err(), "the empty layer is refused");
        } else {
            check_against_scan(&mut app, &written, group, label);
        }
    }
}

/// The ordinary group's nominal outside-stroke qualification is unchanged by
/// the clipping fix: F's stroked grouped-child box and faint pixel still export.
#[test]
fn a_plain_group_keeps_its_stroke_box_qualification_after_the_clipping_fix() {
    let (mut app, written, _open) = app(60, 60);
    let layer = painted(&mut app, "Square", "#000000", Some((16, 16, 24, 24)));
    app.run("layer.layerStyle.stroke", json!({"layer": layer, "size": 5, "position": "outside", "color": "#000000"})).unwrap();
    painted(&mut app, "Faint", "#ff0000", Some((49, 16, 1, 1)));
    app.run("layer.setProps", json!({"layer": active(&app), "opacity": 1.0 / 255.0})).unwrap();
    app.run("select.allLayers", json!({})).unwrap();
    app.run("layer.new.groupFromLayers", json!({"name": "Framed"})).unwrap();
    let group = active(&app);
    let (w, h, _layout, data) = png(&export_as(&mut app, &written, &fields(Some(group))));
    assert_eq!((w, h), (39, 34), "the group's union reaches x49 and keeps the 34-row stroke box");
    assert_eq!(px(&data, w, 4, 38, 5), vec![255, 0, 0, 1], "the faint red child keeps alpha 1 and its colour");
}

/// The forward base scan must match the original per-child reverse lookup on
/// small combinations, and stay linear on a long clipping chain. Structure,
/// not a timing threshold: the same document is exported once, and the real
/// PNG is compared with the same object's original full-canvas scan.
#[test]
fn a_long_clipping_chain_keeps_its_single_pass_bounds() {
    use photocraft_doc::{Adjustment, Layer, LayerContent, PixelFormat};

    let dot = |name: &str, clipped: bool, visible: bool, adj: bool, color: [f32; 4]| {
        let mut l = if adj { Layer::new(name, LayerContent::Adjustment(Adjustment::Invert)) } else { Layer::raster(name, PixelFormat::RGBA8) };
        if !adj {
            l.surface_mut().unwrap().write_region(Rect::new(20, 24, 21, 25), &color);
        }
        l.clipped = clipped;
        l.visible = visible;
        l
    };
    // A plain base, then a long run of clipped children: the base's own pixels
    // bound the whole run; the scan never rescan the prefix for each child.
    let mut children: Vec<Layer> = vec![dot("Base", false, true, false, [1.0, 0.0, 0.0, 1.0])];
    for i in 0..4000 {
        children.push(dot(&format!("C{i}"), true, true, false, [0.0, 0.5, 1.0, 1.0]));
    }
    let (mut app, written, _open) = app(60, 60);
    let r = app.run("layer.new.group", json!({"name": "Chain"})).unwrap();
    let group = r["layer"].as_u64().unwrap();
    app.session
        .edit("pc246 chain", |doc, active| {
            let l = doc.layer_mut(LayerId(group)).unwrap();
            let LayerContent::Group(g) = &mut l.content else { return Err(photocraft_engine::EngineError::Other("a group".into())) };
            g.children = children;
            *active = Some(LayerId(group));
            Ok(())
        })
        .unwrap();
    assert_eq!(app.session.active().unwrap().doc.layer(LayerId(group)).and_then(Layer::children).unwrap().len(), 4001);
    check_against_scan(&mut app, &written, group, "long clipping chain");
    let (w, h, _layout, _data) = png(&export_as(&mut app, &written, &fields(Some(group))));
    assert_eq!((w, h), (1, 1), "the chain's real painted extent is the single dot");
}

/// Base switches, hidden bases and clipped adjustments in one forward pass:
/// a clipped adjustment must not become the next base, a hidden plain or
/// adjustment base must still be seen while the visible children are bound,
/// and consecutive orphan clipping layers each keep their own pixels.
#[test]
fn forward_base_scan_matches_the_original_clipping_rules() {
    use photocraft_doc::{Adjustment, Layer, LayerContent, PixelFormat};

    let item = |name: &str, clipped: bool, visible: bool, adj: bool, x: i32, color: [f32; 4]| {
        let mut l = if adj { Layer::new(name, LayerContent::Adjustment(Adjustment::Invert)) } else { Layer::raster(name, PixelFormat::RGBA8) };
        if !adj {
            l.surface_mut().unwrap().write_region(Rect::new(x, 24, x + 1, 25), &color);
        }
        l.clipped = clipped;
        l.visible = visible;
        l
    };
    let cases: Vec<(&str, Vec<Layer>, (u32, u32))> = vec![
        ("hidden plain base", vec![item("H", false, false, false, 20, [1., 0., 0., 1.]), item("Dot", true, true, false, 22, [0., 0.5, 1., 1.])], (1, 1)),
        ("hidden adjustment base", vec![item("H", false, false, true, 20, [0.; 4]), item("Dot", true, true, false, 22, [0., 0.5, 1., 1.])], (1, 1)),
        (
            "clipped adjustment does not reset the base",
            vec![
                item("Base", false, true, false, 20, [1., 0., 0., 1.]),
                item("Adj", true, true, true, 20, [0.; 4]),
                item("Dot", true, true, false, 22, [0., 0.5, 1., 1.]),
            ],
            (1, 1),
        ),
        (
            "consecutive orphan clipped layers",
            vec![item("A", true, true, false, 20, [1., 0., 0., 1.]), item("B", true, true, false, 22, [0., 0.5, 1., 1.])],
            (3, 1),
        ),
    ];
    for (label, children, size) in cases {
        let (mut app, written, _open) = app(60, 60);
        let r = app.run("layer.new.group", json!({"name": "Plain"})).unwrap();
        let group = r["layer"].as_u64().unwrap();
        app.session
            .edit("pc246 base cases", |doc, active| {
                let l = doc.layer_mut(LayerId(group)).unwrap();
                let LayerContent::Group(g) = &mut l.content else { return Err(photocraft_engine::EngineError::Other("a group".into())) };
                g.children = children;
                *active = Some(LayerId(group));
                Ok(())
            })
            .unwrap();
        // The original per-child reverse lookup, on the same child list, is the
        // authority for which children the union reads; the new forward scan
        // must select the same ones.
        let children = app.session.active().unwrap().doc.layer(LayerId(group)).and_then(Layer::children).unwrap();
        let mut original = Vec::new();
        for (i, c) in children.iter().enumerate().filter(|(_, c)| c.visible) {
            let base = if c.clipped { children[..i].iter().rev().find(|s| !s.clipped) } else { None };
            if !base.is_some_and(|s| !matches!(s.content, LayerContent::Adjustment(_))) {
                original.push(c.name.clone());
            }
        }
        let mut forward = Vec::new();
        let mut plain = false;
        for c in children {
            if !c.clipped {
                plain = !matches!(c.content, LayerContent::Adjustment(_));
            }
            if c.visible && !(c.clipped && plain) {
                forward.push(c.name.clone());
            }
        }
        assert_eq!(forward, original, "{label}: the forward scan reads the same children as the original lookup");
        let (want, _) = scan(&app, group);
        if want.is_empty() {
            assert!(source_document(&app, &fields(Some(group))).is_err(), "{label}: a group with no painted pixels stays empty");
        } else {
            check_against_scan(&mut app, &written, group, label);
            let (w, h, _layout, _data) = png(&export_as(&mut app, &written, &fields(Some(group))));
            assert_eq!((w, h), size, "{label}: the real painted extent is exported");
        }
    }
}

/// A nested group starts its own base scan: the outer group's plain base must
/// not be inherited by the inner group's children.
#[test]
fn a_nested_group_starts_its_own_base_scan() {
    use photocraft_doc::{Layer, LayerContent, PixelFormat};
    let (mut app, written, _open) = app(60, 60);
    let r = app.run("layer.new.group", json!({"name": "Outer"})).unwrap();
    let outer = r["layer"].as_u64().unwrap();
    app.session
        .edit("pc246 nested base", |doc, active| {
            let mut base = Layer::raster("Base", PixelFormat::RGBA8);
            base.surface_mut().unwrap().write_region(Rect::new(20, 24, 21, 25), &[1.0, 0.0, 0.0, 1.0]);
            let mut dot = Layer::raster("Dot", PixelFormat::RGBA8);
            dot.surface_mut().unwrap().write_region(Rect::new(24, 24, 25, 25), &[0.0, 0.5, 1.0, 1.0]);
            dot.clipped = true;
            let inner = Layer::group("Inner", vec![dot]);
            let l = doc.layer_mut(LayerId(outer)).unwrap();
            let LayerContent::Group(g) = &mut l.content else { return Err(photocraft_engine::EngineError::Other("a group".into())) };
            g.children = vec![base, inner];
            *active = Some(LayerId(outer));
            Ok(())
        })
        .unwrap();
    check_against_scan(&mut app, &written, outer, "nested group base isolation");
    let (w, h, _layout, _data) = png(&export_as(&mut app, &written, &fields(Some(outer))));
    assert_eq!((w, h), (5, 1), "both the outer base and the inner orphan's dot are exported");
}
