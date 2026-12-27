//! #9329 PR A: a pixel change damages only the tiles that changed, and command rects are hints
//! checked against them.

use super::*;
use photocraft_geom::TILE_SIZE;

fn session(w: u32, h: u32) -> Session {
    let mut s = crate::session();
    s.execute("file.new", json!({"width": w, "height": h})).unwrap();
    s
}

fn doc(s: &Session) -> std::sync::Arc<Document> {
    s.active().unwrap().doc.clone()
}

fn damage(s: &Session) -> Option<Rect> {
    s.active().unwrap().last_damage
}

// Original sloping raster from the compositor's clear-backdrop shadow test.
fn shadow_base() -> Document {
    use photocraft_color::{Color, ColorMode, SampleType};
    use photocraft_doc::Effect;
    let mut d = Document::new("edge", photocraft_geom::Size::new(64, 48), ColorMode::Rgb, SampleType::U8);
    let mut base = Layer::raster("base", d.pixel_format());
    for y in 12..36 {
        base.surface_mut().unwrap().fill_rect(Rect::new(17 + (y - 12) / 2, y, 44, y + 1), &[0.2, 0.5, 0.6, 1.0]);
    }
    let Effect::DropShadow(mut shadow) = Effect::default_drop_shadow() else { panic!("a drop shadow") };
    shadow.color = Color::BLACK;
    shadow.use_global_light = false;
    shadow.angle = 0.0;
    shadow.distance = 4.0;
    shadow.size = 8.0;
    shadow.spread = 0.25;
    shadow.common.opacity = 1.0;
    base.effects.items.push(Effect::DropShadow(shadow));
    d.layers.push(base);
    d
}

/// Paste just the reported damage over the last frame and compare every pixel.
fn stale_pixels(before: &Document, after: &Document, rect: Option<Rect>) -> usize {
    let rect = rect.expect("bounded edit");
    assert_ne!(rect, after.bounds());
    let mut patched = photocraft_compose::render(before, before.bounds());
    let part = photocraft_compose::render(after, rect);
    for y in rect.y0..rect.y1 {
        for x in rect.x0..rect.x1 {
            patched.px[y as usize * patched.rect.width() as usize + x as usize] = part.get(x, y);
        }
    }
    let cold = photocraft_compose::render(after, after.bounds());
    patched.px.iter().zip(&cold.px).filter(|(p, q)| p != q).count()
}

#[test]
fn clipping_changes_refresh_the_shadow_in_both_directions() {
    let mut before = shadow_base();
    let mut child = Layer::raster("clip", before.pixel_format());
    child.clipped = true;
    let mut after = before.clone();
    after.layers.push(child);
    let check = |a: &Document, b: &Document| stale_pixels(a, b, step_damage(a, b));
    let empty = [check(&before, &after), check(&after, &before)];
    before.layers[0].opacity = 0.5;
    after.layers[0].opacity = 0.5;
    assert_eq!(step_damage(&before, &after), Some(Rect::EMPTY));
    after.layers[0].opacity = 1.0;
    after.layers[1].surface_mut().unwrap().fill_rect(Rect::new(25, 18, 28, 21), &[1.0; 4]);
    before = after.clone();
    before.layers[1].visible = false;
    let visible = [check(&before, &after), check(&after, &before)];
    assert_eq!([empty, visible], [[0; 2]; 2]);

    // A second visible child keeps the same exterior. Hiding the small patch
    // must still damage only its own pixels.
    let mut other = Layer::raster("second", before.pixel_format());
    other.clipped = true;
    before.layers.push(other.clone());
    after.layers.push(other);
    let patch = photocraft_compose::change_bounds(&after.layers[1], after.bounds());
    assert_eq!(step_damage(&before, &after), patch);
    assert_eq!(step_damage(&after, &before), patch);
}

#[test]
fn a_mask_hint_cannot_cut_off_a_new_clipping_groups_exterior() {
    let mut d = shadow_base();
    let anchor = d.layers[0].id;
    let mut hidden = Layer::raster("hidden", d.pixel_format());
    hidden.clipped = true;
    hidden.visible = false;
    d.layers.push(hidden);
    let mut s = crate::session();
    s.add_document(d, None);
    let before = doc(&s);
    // The adjustment brush inserts above the active layer, then hints the painted mask.
    let patch = Rect::new(25, 18, 28, 21);
    s.edit("paint mask", |d, _| {
        let mut adj = Layer::new("adjust", LayerContent::Adjustment(photocraft_doc::Adjustment::Invert));
        let mut mask = photocraft_doc::LayerMask::hide_all();
        mask.surface.fill_rect(patch, &[1.0]);
        adj.mask = Some(mask);
        crate::layer_place::insert_new(d, Some(anchor), adj, crate::layer_place::Place::Auto);
        Ok(())
    })
    .unwrap();
    assert!(doc(&s).layers[1].clipped);
    s.hint_damage(patch);
    assert_eq!(stale_pixels(&before, &doc(&s), damage(&s)), 0);
}

#[test]
fn a_hint_after_an_unbounded_step_keeps_both_clipping_visibility_changes() {
    use photocraft_doc::VideoData;
    let mut d = shadow_base();
    let fmt = d.pixel_format();
    let mut video = Layer::raster("video", fmt);
    video.visible = false;
    video.video = Some(VideoData::new(vec![photocraft_raster::Surface::new(fmt)], 24.0));
    let base = d.layers.pop().unwrap();
    let mut clip = Layer::raster("clip", fmt);
    clip.clipped = true;
    let id = clip.id;
    let patch = Rect::new(25, 18, 28, 21);
    clip.surface_mut().unwrap().fill_rect(patch, &[1.0; 4]);
    d.layers.push(video);
    d.layers.push(Layer::group("nested", vec![base, clip]));
    let mut s = crate::session();
    s.add_document(d, None);
    let missed = [false, true].map(|visible| {
        let before = doc(&s);
        s.edit("visibility", |d, _| {
            d.layer_mut(id).unwrap().visible = visible;
            Ok(())
        })
        .unwrap();
        assert!(damage(&s).is_none());
        s.hint_damage(patch);
        stale_pixels(&before, &doc(&s), damage(&s).map(|r| r.intersect(&before.bounds())))
    });
    assert_eq!(missed, [0, 0]);
}

#[test]
fn a_nested_stroke_tracks_clipping_through_edits_and_history() {
    use photocraft_doc::{BlendMode, Effect, FxCommon, FxPaint, StrokeFx, StrokePosition};
    let mut d = shadow_base();
    let mut base = d.layers.pop().unwrap();
    base.effects.items = vec![Effect::Stroke(StrokeFx {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        paint: FxPaint::Color(photocraft_color::Color::WHITE),
        position: StrokePosition::Outside,
        size: 4.0,
        overprint: false,
    })];
    let expected = photocraft_compose::change_bounds(&base, d.bounds());
    let child = Layer::raster("empty", d.pixel_format());
    let id = child.id;
    d.layers.push(Layer::group("nested", vec![base, child]));
    let mut s = crate::session();
    s.add_document(d, None);
    for command in ["layer.createClippingMask", "edit.undo", "edit.redo", "layer.hideLayers", "layer.showLayers", "layer.delete", "edit.undo"] {
        let before = doc(&s);
        let params = if command.starts_with("edit.") { json!({}) } else { json!({"layer": id.0}) };
        s.execute(command, params).unwrap();
        assert_eq!(damage(&s), expected, "{command}");
        assert_eq!(stale_pixels(&before, &doc(&s), damage(&s)), 0, "{command}");
    }
}

/// The composite of `after` equals `before`'s outside `damage`.
fn unchanged_outside(before: &Document, after: &Document, damage: Rect) -> bool {
    let (x, y) = (photocraft_compose::render(before, before.bounds()), photocraft_compose::render(after, after.bounds()));
    let w = before.bounds().width() as i32;
    x.px.iter().zip(&y.px).enumerate().all(|(i, (p, q))| p == q || damage.contains(i as i32 % w, i as i32 / w))
}

fn rectangular_group() -> Document {
    use photocraft_doc::{ColorMode, Path, SampleType, Subpath, VectorMask};
    let mut doc = Document::new("damage", photocraft_geom::Size::new(400, 180), ColorMode::Rgb, SampleType::U8);
    let mut paint = Layer::raster("opaque", doc.pixel_format());
    paint.surface_mut().unwrap().fill_rect(Rect::new(0, 0, 143, 139), &[1.0; 4]);
    let mut group = Layer::group("window", vec![paint]);
    let phase = 0.5 - 1.0 / 2048.0;
    let (l, t, r, b) = (3.0 + phase, 5.0 + phase, 133.25, 132.75);
    group.vector_mask = Some(VectorMask::new(Path::new(vec![Subpath::polygon(&[(r, b), (r, t), (l, t), (l, b)])])));
    doc.layers.push(group);
    doc
}

#[test]
fn a_change_of_clipping_base_refreshes_the_rectangular_group_mask() {
    let doc = rectangular_group();
    let mut with = doc.clone();
    let mut clip = Layer::raster("empty", doc.pixel_format());
    clip.clipped = true;
    with.layers.push(clip);
    let mut hidden = with.clone();
    hidden.layers[1].visible = false;
    let mut point = with.clone();
    point.layers[1].surface_mut().unwrap().fill_rect(Rect::new(372, 145, 373, 146), &[1.0; 4]);
    let mut plain = with.clone();
    plain.layers[1].clipped = false;
    for other in [&with, &hidden, &point] {
        for (a, b) in [(&doc, other), (other, &doc)] {
            assert_eq!(stale_pixels(a, b, step_damage(a, b)), 0);
        }
    }
    // Neither a visibility flip nor a regular neighbour changes the run.
    for (a, b) in [(&with, &hidden), (&doc, &plain)] {
        assert_eq!(step_damage(a, b), Some(Rect::EMPTY));
        assert_eq!(step_damage(b, a), Some(Rect::EMPTY));
    }
    let mut general = doc.clone();
    general.layers[0].opacity = 0.75;
    with.layers[0].opacity = 0.75;
    assert_eq!(step_damage(&general, &with), Some(Rect::EMPTY));
}

#[test]
fn a_paint_hint_preserves_nested_group_coverage_even_after_an_unbounded_step() {
    for unbounded in [false, true] {
        let mut d = rectangular_group();
        let fmt = d.pixel_format();
        let base = d.layers.pop().unwrap();
        if unbounded {
            let mut video = Layer::raster("hidden", fmt);
            video.visible = false;
            video.video = Some(photocraft_doc::VideoData::new(vec![photocraft_raster::Surface::new(fmt)], 24.0));
            d.layers.push(video);
        }
        let mut parent = Layer::group("outer", vec![base]);
        parent.effects.items.push(photocraft_doc::Effect::default_drop_shadow());
        let id = parent.id;
        d.layers.push(parent);
        let mut s = crate::session();
        s.add_document(d, None);
        let patch = Rect::new(75, 75, 76, 76);
        for insert in [true, false] {
            let before = doc(&s);
            s.edit("change clipping run", |d, _| {
                let children = d.layer_mut(id).unwrap().children_mut().unwrap();
                if insert {
                    let mut clip = Layer::raster("clip", fmt);
                    clip.clipped = true;
                    clip.visible = false;
                    children.push(clip);
                } else {
                    children.pop();
                }
                Ok(())
            })
            .unwrap();
            assert_eq!(damage(&s).is_none(), unbounded);
            s.hint_damage(patch);
            assert_eq!(stale_pixels(&before, &doc(&s), damage(&s).map(|r| r.intersect(&before.bounds()))), 0);
        }
    }
}

fn overlay_chain(width: u32) -> Document {
    use photocraft_color::{BlendMode, ColorMode, SampleType};
    use photocraft_geom::Size;

    let mut chain = Document::new("chain", Size::new(width, 1), ColorMode::Rgb, SampleType::U8);
    for (gray, alpha, opacity, mode) in [(51, 255, 255, BlendMode::Normal), (28, 255, 222, BlendMode::Normal), (255, 70, 255, BlendMode::Overlay)] {
        let mut layer = Layer::raster("layer", PixelFormat::RGBA8);
        let v = gray as f32 / 255.0;
        layer.surface_mut().unwrap().fill_rect(chain.bounds(), &[v, v, v, alpha as f32 / 255.0]);
        layer.opacity = opacity as f32 / 255.0;
        layer.blend = mode;
        chain.layers.push(layer);
    }
    chain
}

#[test]
fn identity_shadow_keeps_unpainted_neighbors_through_undo_and_redo() {
    use photocraft_color::{BlendMode, Color};
    use photocraft_compose::{PrefixCache, render, render_cached};
    use photocraft_doc::{Effect, FxCommon, LayerMask};

    // The last split also rounds to zero dilation and a single blur tap.
    for (size, spread) in [(0.0, 0.0), (1.0, 0.0), (1.25, 0.25)] {
        let mut d = overlay_chain(1537);
        let clear = render(&d, Rect::new(597, 0, 604, 1));
        let mut mark = Layer::raster("shadow", PixelFormat::RGBA8);
        let id = mark.id;
        mark.surface_mut().unwrap().write_pixel(0, 0, &[1.0; 4]);
        let Effect::DropShadow(mut shadow) = Effect::default_drop_shadow() else { panic!("a drop shadow") };
        shadow.size = size;
        shadow.spread = spread;
        shadow.distance = 600.0;
        shadow.use_global_light = false;
        shadow.angle = 180.0;
        mark.effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Dissolve, 1.0), color: Color::WHITE });
        mark.effects.items.push(Effect::DropShadow(shadow));
        // Hide the only projected tap. Growing the map must leave the entire gap alone.
        let mut mask = LayerMask::reveal_all();
        mask.surface.write_pixel(600, 0, &[0.0]);
        mark.mask = Some(mask);
        mark.advanced.layer_mask_hides_effects = true;
        d.layers.push(mark);
        let mut s = crate::session();
        s.add_document(d, None);
        let cache = PrefixCache::default();
        let mut prev = doc(&s);
        let bounds = prev.bounds();
        let mut displayed = render_cached(&prev, bounds, &cache);
        assert_eq!(displayed, render(&prev, bounds));
        assert_eq!(displayed.px[597..=603], clear.px);
        let mut check = |s: &Session| {
            let next = doc(s);
            let dirty = step_damage(&prev, &next).unwrap();
            assert_eq!(damage(s), Some(dirty));
            // Growing or shrinking the shadow map invalidates its full span, even under the mask.
            assert_eq!(dirty, bounds);
            let full = render(&next, bounds);
            assert_eq!(full.px[597..=603], clear.px, "size={size}, {dirty:?}");
            for x in 597..=603 {
                assert_eq!(full.px[x as usize], render(&next, Rect::new(x, 0, x + 1, 1)).px[0]);
            }
            let patch = render_cached(&next, dirty, &cache);
            displayed.px[dirty.x0 as usize..dirty.x1 as usize].copy_from_slice(&patch.px);
            assert_eq!(displayed, full);
            assert_eq!(render_cached(&next, bounds, &cache), full);
            // The full-row patch has already warmed the tiles around the projection.
            let hits = cache.hits();
            assert_eq!(render_cached(&next, bounds, &cache), full);
            assert!(cache.hits() > hits);
            prev = next;
        };
        paint(&mut s, id, Rect::new(1536, 0, 1537, 1), [1.0; 4]);
        check(&s);
        assert!(s.undo());
        check(&s);
        assert!(s.redo());
        check(&s);
    }
}

#[test]
fn rgb8_local_edits_preserve_pixels_outside_step_damage() {
    use photocraft_color::Color;
    use photocraft_compose::{PrefixCache, render, render_cached, render_tiled};
    use photocraft_doc::{Adjustment, BlendMode, Effect, FxCommon, SmartObject, SmartSource};
    use photocraft_geom::{Affine, Size};

    let chain = overlay_chain(520);
    let invert = || Layer::new("invert", LayerContent::Adjustment(Adjustment::Invert));
    let check_at = |before: &Document, after: &Document, untouched: Option<i32>| {
        let probe = if before.bounds().width() > 800 { 800 } else { 300 };
        let cache = PrefixCache::default();
        for (a, b) in [(before, after), (after, before)] {
            let damage = step_damage(a, b).unwrap();
            let full = render(b, b.bounds());
            if let Some(x) = untouched {
                assert!(!damage.contains(x, 0), "damage={damage:?}");
                assert!(!damage.contains(probe, 0));
            } else {
                // A second distant dot changes the map domain, but not these two gap pixels.
                assert_eq!(damage, b.bounds());
                let old = render(a, a.bounds());
                for x in [300, 800] {
                    assert_eq!(old.px[x].map(f32::to_bits), full.px[x].map(f32::to_bits), "x={x}");
                }
            }
            let mut displayed = render_cached(a, a.bounds(), &cache);
            if !damage.is_empty() {
                let patch = render_cached(b, damage, &cache);
                displayed.px[damage.x0 as usize..damage.x1 as usize].copy_from_slice(&patch.px);
            }
            assert_eq!(full, render_tiled(b, b.bounds(), 520));
            assert_eq!(full, render_cached(b, b.bounds(), &cache));
            assert_eq!(full.px[300], render(b, Rect::new(300, 0, 301, 1)).px[0]);
            if probe != 300 {
                assert_eq!(full.px[probe as usize], render(b, Rect::new(probe, 0, probe + 1, 1)).px[0]);
            }
            for (x, (p, q)) in displayed.px.iter().zip(&full.px).enumerate() {
                assert_eq!(p.map(f32::to_bits), q.map(f32::to_bits), "x={x}, damage={damage:?}");
            }
        }
    };
    let check = |a: &Document, b: &Document| check_at(a, b, Some(300));
    let mut adjusted = chain.clone();
    adjusted.layers.push(Layer::group("through", vec![invert()]));
    let mut hidden = adjusted.clone();
    let mut clip = Layer::raster("hidden", PixelFormat::RGBA8);
    clip.visible = false;
    clip.clipped = true;
    hidden.layers.push(clip);
    check(&adjusted, &hidden);
    let mut wrapped = chain.clone();
    let children = std::mem::take(&mut *wrapped.layers);
    wrapped.layers.push(Layer::group("through", children));
    let mut clipped = wrapped.clone();
    clipped.layers.push(hidden.layers.pop().unwrap());
    check(&wrapped, &clipped);
    clipped.layers.last_mut().unwrap().visible = true;
    check(&wrapped, &clipped);
    clipped.layers.last_mut().unwrap().surface_mut().unwrap().write_pixel(519, 0, &[0.0, 0.0, 0.0, 1.0]);
    check(&wrapped, &clipped);
    let mut off = clipped.clone();
    off.layers.last_mut().unwrap().visible = false;
    check(&off, &clipped);

    let visibility = |doc: &Document, index: usize| {
        let mut off = doc.clone();
        off.layers[index].visible = false;
        let probe = if doc.bounds().width() > 800 { 800 } else { 300 };
        check_at(&off, doc, Some(probe));
    };

    let mut sparse = chain.clone();
    let mut dot = Layer::raster("dot", PixelFormat::RGBA8);
    dot.surface_mut().unwrap().write_pixel(519, 0, &[1.0; 4]);
    let mut group = Layer::group("masked", vec![dot]);
    let mut mask = photocraft_doc::LayerMask::reveal_all();
    for x in 0..256 {
        mask.surface.write_pixel(x, 0, &[x as f32 / 255.0]);
    }
    mask.surface.write_pixel(300, 0, &[128.0 / 255.0]);
    group.mask = Some(mask);
    sparse.layers.insert(1, group);
    visibility(&sparse, 1);
    let effects = [
        (BlendMode::Normal, false, false),
        (BlendMode::Normal, true, false),
        (BlendMode::Dissolve, false, false),
        (BlendMode::Normal, false, true),
        (BlendMode::Dissolve, false, true),
    ];
    for (mode, interior, grouped) in effects {
        let mut styled = chain.clone();
        let mut mark = Layer::raster("mark", PixelFormat::RGBA8);
        mark.surface_mut().unwrap().write_pixel(0, 0, &[1.0; 4]);
        let id = mark.id;
        if grouped {
            mark = Layer::group("styled", vec![mark]);
            mark.blend = BlendMode::Normal;
            if mode == BlendMode::Dissolve {
                mark.children_mut().unwrap().push(invert());
            }
        }
        mark.effects.items.push(Effect::ColorOverlay { common: FxCommon::new(mode, 1.0), color: Color::BLACK });
        mark.advanced.blend_interior = interior;
        styled.layers.push(mark);
        let mut painted = styled.clone();
        painted.layer_mut(id).unwrap().surface_mut().unwrap().write_pixel(519, 0, &[1.0; 4]);
        check(&styled, &painted);
    }

    for (end, distance) in [(519, 0.0), (1536, 600.0)] {
        let mut doc = chain.clone();
        if end > 519 {
            doc.size = Size::new(end as u32 + 1, 1);
            let bounds = doc.bounds();
            for l in doc.layers.iter_mut() {
                let s = l.surface_mut().unwrap();
                let v = s.rgba(0, 0);
                s.fill_rect(bounds, &v);
            }
        }
        let mut mark = Layer::raster("shadow", PixelFormat::RGBA8);
        mark.surface_mut().unwrap().write_pixel(0, 0, &[1.0; 4]);
        let mut shadow = Effect::default_drop_shadow();
        if let Effect::DropShadow(s) = &mut shadow {
            s.size = 0.0;
            s.distance = distance;
            s.use_global_light = false;
            s.angle = 180.0;
            if distance == 0.0 {
                let points =
                    [(0.0, 0.0), (0.5, 1.0), (1.0, 0.0)].into_iter().map(|(input, output)| photocraft_doc::adjust::CurvePoint { input, output }).collect();
                s.contour = photocraft_doc::Contour::Custom { name: String::new(), points, corners: vec![true; 3] };
            }
        }
        mark.effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Dissolve, 1.0), color: Color::WHITE });
        mark.effects.items.push(shadow);
        if distance > 0.0 {
            let mut shifted = doc.clone();
            let mut lone = mark.clone();
            lone.surface_mut().unwrap().write_pixel(0, 0, &[0.0; 4]);
            lone.surface_mut().unwrap().write_pixel(200, 0, &[1.0; 4]);
            shifted.layers.push(lone);
            visibility(&shifted, 3);
            // A projection beyond the map apron can itself appear when the
            // map grows. Hide that ink to isolate the unchanged gap.
            let mut mask = photocraft_doc::LayerMask::reveal_all();
            mask.surface.write_pixel(distance as i32, 0, &[0.0]);
            mark.mask = Some(mask);
            mark.advanced.layer_mask_hides_effects = true;
        }
        doc.layers.push(mark);
        let mut both = doc.clone();
        both.layers.last_mut().unwrap().surface_mut().unwrap().write_pixel(end, 0, &[1.0; 4]);
        check_at(&doc, &both, (distance == 0.0).then_some(300));
    }
    let clips = [(false, 1.0, PixelFormat::RGBA8), (false, 0.5, PixelFormat::RGBA8), (true, 0.5, PixelFormat::RGBA8), (false, 1.0, PixelFormat::RGBA16)];
    for (smart, opacity, format) in clips {
        let mut chain = chain.clone();
        if smart {
            let base = chain.layers.last_mut().unwrap();
            base.content = LayerContent::Smart(SmartObject::new(SmartSource::Linked { path: "source".into() }, Affine::IDENTITY, base.surface().cloned()));
        }
        let mut clipped = chain.clone();
        let mut empty = Layer::raster("empty", format);
        empty.clipped = true;
        empty.opacity = opacity;
        clipped.layers.push(empty);
        check(&chain, &clipped);
        let mut painted = clipped.clone();
        painted.layers.last_mut().unwrap().surface_mut().unwrap().write_pixel(519, 0, &[0.0, 0.0, 0.0, 1.0]);
        assert_ne!(render(&clipped, clipped.bounds()).px[519], render(&painted, painted.bounds()).px[519]);
        let mut hidden = painted.clone();
        hidden.layers.last_mut().unwrap().visible = false;
        check(&clipped, &painted);
        check(&hidden, &painted);
        if smart {
            let mut child = painted.layers.pop().unwrap();
            child.clipped = false;
            child.opacity = 1.0;
            let mut group = Layer::group("clip", vec![child]);
            group.blend = BlendMode::Normal;
            group.clipped = true;
            painted.layers.push(group);
            let mut hidden = painted.clone();
            hidden.layers.last_mut().unwrap().visible = false;
            check(&hidden, &painted);
            assert_ne!(render(&hidden, hidden.bounds()).px[519], render(&painted, painted.bounds()).px[519]);
            let mut interior = painted.clone();
            interior.layers.last_mut().unwrap().advanced.blend_interior = true;
            check(&painted, &interior);
            let mut adjusted = painted.clone();
            adjusted.layers.last_mut().unwrap().children_mut().unwrap().push(invert());
            let mut off = adjusted.clone();
            off.layers.last_mut().unwrap().children_mut().unwrap()[1].visible = false;
            check(&off, &adjusted);
            let mut both = painted.clone();
            let child = &mut both.layers.last_mut().unwrap().children_mut().unwrap()[0];
            child.surface_mut().unwrap().write_pixel(0, 0, &[0.0, 0.0, 0.0, 1.0]);
            check(&painted, &both);
        }
    }
}

/// The tiles `r` overlaps, as one rect.
fn tiles_of(r: Rect) -> Rect {
    let down = |v: i32| v.div_euclid(TILE_SIZE) * TILE_SIZE;
    Rect::new(down(r.x0), down(r.y0), down(r.x1 - 1) + TILE_SIZE, down(r.y1 - 1) + TILE_SIZE)
}

/// A new pixel layer with `rects` filled opaque, through one plain edit.
fn layer_with(s: &mut Session, rects: &[(Rect, [f32; 4])]) -> LayerId {
    let id = LayerId(s.execute("layer.new.layer", json!({})).unwrap()["layer"].as_u64().unwrap());
    s.edit("paint", |doc, _| {
        let surf = doc.layer_mut(id).unwrap().surface_mut().unwrap();
        for (r, px) in rects {
            surf.fill_rect(*r, px);
        }
        Ok(())
    })
    .unwrap();
    id
}

fn full_layer(s: &mut Session) -> LayerId {
    let canvas = doc(s).bounds();
    layer_with(s, &[(canvas, [0.4, 0.5, 0.6, 1.0])])
}

/// One plain edit of layer `id`'s pixels, returning the documents on either side.
fn paint(s: &mut Session, id: LayerId, r: Rect, px: [f32; 4]) -> (std::sync::Arc<Document>, std::sync::Arc<Document>) {
    let before = doc(s);
    s.edit("paint", |doc, _| {
        doc.layer_mut(id).unwrap().surface_mut().unwrap().fill_rect(r, &px);
        Ok(())
    })
    .unwrap();
    (before, doc(s))
}

// A single opaque dot on white. Adding a second dot stretches the map over the gap.
fn shadow_row(width: u32, distance: f32, contour: &str) -> (Document, LayerId) {
    use photocraft_color::{Color, ColorMode, SampleType};
    use photocraft_doc::{BlendMode, Effect, FxCommon};
    let mut d = Document::new("gap", photocraft_geom::Size::new(width, 1), ColorMode::Rgb, SampleType::U8);
    let mut paper = Layer::raster("paper", d.pixel_format());
    paper.surface_mut().unwrap().fill_rect(d.bounds(), &[1.0; 4]);
    let mut dots = Layer::raster("dots", d.pixel_format());
    dots.surface_mut().unwrap().fill_rect(Rect::new(0, 0, 1, 1), &[1.0; 4]);
    let id = dots.id;
    let Effect::DropShadow(mut shadow) = Effect::default_drop_shadow() else { panic!("a drop shadow") };
    shadow.use_global_light = false;
    shadow.angle = 180.0;
    shadow.distance = distance;
    shadow.size = 0.0;
    shadow.contour = crate::layer_style::builtin_contour(contour).unwrap();
    // Keep the original continuous shadow and whole-region maps.
    dots.effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Dissolve, 1.0), color: Color::BLACK });
    dots.effects.items.push(Effect::DropShadow(shadow));
    d.layers.push(paper);
    d.layers.push(dots);
    (d, id)
}

fn check_shadow_row(d: Document, id: LayerId, probe: i32, changes: bool) {
    use photocraft_compose::{Buffer, render};
    let canvas = d.bounds();
    let mut s = crate::session();
    s.add_document(d, None);
    let dab = Rect::new(canvas.x1 - 1, 0, canvas.x1, 1);
    let (a, b) = paint(&mut s, id, dab, [1.0; 4]);
    let old = render(&a, canvas);
    let new = render(&b, canvas);
    assert_eq!(new.get(probe, 0)[0] < old.get(probe, 0)[0], changes);
    if canvas.contains(800, 0) {
        assert_eq!(old.get(800, 0), new.get(800, 0));
    }
    let check = |s: &Session, previous: &Buffer, expected: &Buffer| {
        let r = damage(s).expect("bounded by the shadow").intersect(&canvas);
        if !changes {
            assert!(!r.contains(probe, 0), "a local shadow keeps a local redraw");
        }
        let mut patched = previous.clone();
        let part = render(&doc(s), r);
        for x in r.x0..r.x1 {
            patched.px[x as usize] = part.get(x, 0);
        }
        let stale = patched.px.iter().zip(&expected.px).position(|(p, q)| p.map(f32::to_bits) != q.map(f32::to_bits));
        assert_eq!(stale, None, "first stale pixel after redraw of {r:?}");
    };
    s.hint_damage(dab);
    check(&s, &old, &new);
    assert!(s.undo());
    check(&s, &new, &old);
    assert!(s.redo());
    check(&s, &old, &new);
    paint(&mut s, id, dab, [0.0; 4]);
    s.hint_damage(dab);
    check(&s, &new, &old);
}

#[test]
fn distant_shadow_survives_a_narrow_hint_and_history() {
    let (d, id) = shadow_row(1537, 600.0, "Linear");
    check_shadow_row(d, id, 600, true);
}

#[test]
fn a_shadow_contour_only_repaints_the_gap_when_zero_casts_a_shadow() {
    for (contour, changes) in [("Cone", false), ("Cone - Inverted", true)] {
        let (d, id) = shadow_row(520, 0.0, contour);
        check_shadow_row(d, id, 300, changes);
    }
}

#[test]
fn a_group_shadow_keeps_its_ancestors_reach_even_after_an_unbounded_step() {
    use photocraft_doc::{Effect, VideoData};
    for unknown in [false, true] {
        let (mut d, id) = shadow_row(800, 0.0, "Cone - Inverted");
        let mut child = d.layers.pop().unwrap();
        let effects = std::mem::take(&mut child.effects);
        let mut group = Layer::group("shadow", vec![child]);
        group.effects = effects;
        let mut parent = Layer::group("outer", vec![group]);
        let Effect::DropShadow(mut shadow) = Effect::default_drop_shadow() else { panic!("a drop shadow") };
        shadow.use_global_light = false;
        shadow.angle = 180.0;
        shadow.distance = 10.0;
        shadow.size = 0.0;
        parent.effects.items.push(Effect::DropShadow(shadow));
        if unknown {
            let fmt = d.pixel_format();
            let mut video = Layer::raster("video", fmt);
            video.visible = false;
            video.video = Some(VideoData::new(vec![photocraft_raster::Surface::new(fmt)], 24.0));
            d.layers.push(video);
        }
        d.layers.push(parent);
        let mut s = crate::session();
        s.add_document(d, None);
        for x in [519, 400] {
            let dab = Rect::new(x, 0, x + 1, 1);
            let (a, b) = paint(&mut s, id, dab, [1.0; 4]);
            s.hint_damage(dab);
            let r = damage(&s).unwrap().intersect(&a.bounds());
            assert_eq!(r.contains(300, 0), x == 519, "only extending the map repaints its gap");
            assert_eq!(stale_pixels(&a, &b, Some(r)), 0);
        }
    }
}

// Apply the actual damage to the last frame, including a hint for each edit.
fn check_shadow_transition(mut d: Document, id: LayerId, dab: Rect, visibility: bool, unknown: bool, probe: i32) {
    use photocraft_compose::{Buffer, render};
    if unknown {
        let fmt = d.pixel_format();
        let mut video = Layer::raster("video", fmt);
        video.visible = false;
        video.video = Some(photocraft_doc::VideoData::new(vec![photocraft_raster::Surface::new(fmt)], 24.0));
        d.layers.insert(0, video);
    }
    let canvas = d.bounds();
    let mut s = crate::session();
    s.add_document(d, None);
    let check = |s: &Session, previous: &Buffer, expected: &Buffer, hinted: bool| {
        let r = if hinted || !unknown { damage(s).expect("bounded redraw") } else { damage(s).unwrap_or(canvas) }.intersect(&canvas);
        let mut patched = previous.clone();
        let part = render(&doc(s), r);
        for x in r.x0..r.x1 {
            patched.px[x as usize] = part.get(x, 0);
        }
        let stale = patched.px.iter().zip(&expected.px).position(|(p, q)| p.map(f32::to_bits) != q.map(f32::to_bits));
        assert_eq!(stale, None, "redraw {r:?}, visibility {visibility}, unknown {unknown}, hint {hinted}");
    };
    for on in [true, false] {
        let old = render(&doc(&s), canvas);
        s.edit("change shadow source", |d, _| {
            let l = d.layer_mut(id).unwrap();
            if visibility {
                l.visible = on;
            } else {
                l.surface_mut().unwrap().fill_rect(dab, &[if on { 1.0 } else { 0.0 }; 4]);
            }
            Ok(())
        })
        .unwrap();
        s.hint_damage(dab);
        let new = render(&doc(&s), canvas);
        assert_ne!(old.get(probe, 0), new.get(probe, 0));
        check(&s, &old, &new, true);
        if on {
            assert!(s.undo());
            check(&s, &new, &old, false);
            assert!(s.redo());
            check(&s, &old, &new, false);
        }
    }
}

#[test]
fn group_shadows_include_the_gap_to_an_off_canvas_child() {
    for (distance, contour, probe) in [(600.0, "Linear", 600), (0.0, "Cone - Inverted", 300)] {
        for visibility in [false, true] {
            let (mut d, _) = shadow_row(1024, distance, contour);
            let mut near = d.layers.pop().unwrap();
            let effects = std::mem::take(&mut near.effects);
            let mut far = Layer::raster("off canvas", d.pixel_format());
            let outside = Rect::new(2048, 0, 2049, 1);
            far.surface_mut().unwrap().fill_rect(outside, &[1.0; 4]);
            let (id, dab) = if visibility {
                far.visible = false;
                (far.id, outside)
            } else {
                near = Layer::raster("near", d.pixel_format());
                (near.id, Rect::new(0, 0, 1, 1))
            };
            let mut group = Layer::group("shadow", vec![near, far]);
            group.effects = effects;
            d.layers.push(group);
            for unknown in [false, true] {
                check_shadow_transition(d.clone(), id, dab, visibility, unknown, probe);
            }
        }
    }
}

#[test]
fn an_empty_shadow_map_retains_its_coverage_when_painting_the_first_dot() {
    let (mut d, id) = shadow_row(520, 0.0, "Cone - Inverted");
    *d.layer_mut(id).unwrap().surface_mut().unwrap() = photocraft_raster::Surface::new(d.pixel_format());
    for unknown in [false, true] {
        check_shadow_transition(d.clone(), id, Rect::new(519, 0, 520, 1), false, unknown, 0);
    }
}

fn group_over_gap(distance: f32, contour: &str, unknown: bool) -> (Document, LayerId) {
    let (mut d, _) = shadow_row(1024, distance, contour);
    let mut near = d.layers.pop().unwrap();
    let effects = std::mem::take(&mut near.effects);
    let mut far = Layer::raster("off canvas", d.pixel_format());
    far.surface_mut().unwrap().fill_rect(Rect::new(2048, 0, 2049, 1), &[1.0; 4]);
    let mut group = Layer::group("shadow", vec![near, far]);
    group.effects = effects;
    let id = group.id;
    if unknown {
        let fmt = d.pixel_format();
        let mut video = Layer::raster("video", fmt);
        video.visible = false;
        video.video = Some(photocraft_doc::VideoData::new(vec![photocraft_raster::Surface::new(fmt)], 24.0));
        d.layers.push(video);
    }
    d.layers.push(group);
    (d, id)
}

// Only the shadow crosses the window's fractional edge. Its sources stay put.
#[test]
fn rectangular_clipping_changes_cover_descendant_shadow_maps() {
    use photocraft_doc::{Path, Subpath, VectorMask};
    for (probe, unknown) in [(600, false), (600, true), (10, false), (10, true)] {
        let (mut d, _) = group_over_gap(probe as f32, "Linear", unknown);
        let shadow = d.layers.pop().unwrap();
        let child = if unknown { Layer::group("nested", vec![shadow]) } else { shadow };
        let mut window = Layer::group("window", vec![child]);
        let left = f64::from(probe) + 0.5;
        let path = Subpath::polygon(&[(left, -1.0), (700.0, -1.0), (700.0, 2.0), (left, 2.0)]);
        window.vector_mask = Some(VectorMask::new(Path::new(vec![path])));
        let mut clip = Layer::raster("clip", d.pixel_format());
        clip.clipped = true;
        clip.visible = false;
        d.layers.push(window);
        d.layers.push(clip.clone());
        let mut s = crate::session();
        s.add_document(d, None);
        for cmd in ["layer.delete", "edit.undo", "edit.redo"] {
            let before = doc(&s);
            let params = if cmd == "layer.delete" { json!({"layer": clip.id.0}) } else { json!({}) };
            s.execute(cmd, params).unwrap();
            assert_eq!(damage(&s), step_damage(&before, &doc(&s)));
            assert_shadow_row_matches(&before, &s, probe, !unknown);
        }
        for insert in [true, false] {
            let before = doc(&s);
            s.edit("change clipping run", |d, _| {
                if insert {
                    d.layers.push(clip.clone());
                } else {
                    d.layers.pop();
                }
                Ok(())
            })
            .unwrap();
            assert_eq!(damage(&s).is_none(), unknown);
            s.hint_damage(Rect::new(0, 0, 1, 1));
            if probe == 10 {
                assert!(!damage(&s).unwrap().contains(600, 0), "a local shadow keeps a local redraw");
            }
            assert_shadow_row_matches(&before, &s, probe, true);
        }
    }
}

fn assert_shadow_row_matches(before: &Document, s: &Session, probe: i32, bounded: bool) {
    use photocraft_compose::render;
    let canvas = before.bounds();
    let r = if bounded { damage(s).expect("bounded redraw") } else { damage(s).unwrap_or(canvas) }.intersect(&canvas);
    let mut patched = render(before, canvas);
    let after = render(&doc(s), canvas);
    assert_ne!(patched.get(probe, 0), after.get(probe, 0));
    let part = render(&doc(s), r);
    for x in r.x0..r.x1 {
        patched.px[x as usize] = part.get(x, 0);
    }
    let stale = patched.px.iter().zip(&after.px).position(|(p, q)| p.map(f32::to_bits) != q.map(f32::to_bits));
    assert_eq!(stale, None, "first stale pixel after redraw of {r:?} at probe {probe}");
}

#[test]
fn whole_group_edits_cover_nonlocal_shadow_maps() {
    for (cmd, distance, contour, probe) in [("layer.hideLayers", 0.0, "Cone - Inverted", 300), ("layer.delete", 600.0, "Linear", 600)] {
        let (d, id) = group_over_gap(distance, contour, false);
        let mut s = crate::session();
        s.add_document(d, None);
        for command in [cmd, "edit.undo", "edit.redo"] {
            let before = doc(&s);
            let params = if command == cmd { json!({"layer": id.0}) } else { json!({}) };
            s.execute(command, params).unwrap();
            assert_shadow_row_matches(&before, &s, probe, true);
        }
        for unknown in [false, true] {
            let (d, id) = group_over_gap(distance, contour, unknown);
            let group = d.layer(id).unwrap().clone();
            let mut s = crate::session();
            s.add_document(d, None);
            for show in [false, true] {
                let before = doc(&s);
                s.edit("change group", |d, _| {
                    if cmd == "layer.hideLayers" {
                        d.layer_mut(id).unwrap().visible = show;
                    } else if show {
                        d.layers.push(group.clone());
                    } else {
                        d.layers.pop();
                    }
                    Ok(())
                })
                .unwrap();
                s.hint_damage(Rect::new(0, 0, 1, 1));
                assert_shadow_row_matches(&before, &s, probe, true);
            }
        }
    }
}

#[test]
fn a_mask_dab_in_a_shadow_gap_keeps_its_local_damage() {
    for unknown in [false, true] {
        let (mut d, id) = group_over_gap(0.0, "Cone - Inverted", unknown);
        let group = d.layer_mut(id).unwrap();
        group.mask = Some(photocraft_doc::LayerMask::reveal_all());
        group.advanced.layer_mask_hides_effects = true;
        let mut s = crate::session();
        s.add_document(d, None);
        let dab = Rect::new(300, 0, 301, 1);
        for op in ["paint", "edit.undo", "edit.redo", "erase"] {
            let before = doc(&s);
            let edit = !op.starts_with("edit.");
            if edit {
                s.edit(op, |d, _| {
                    d.layer_mut(id).unwrap().mask.as_mut().unwrap().surface.fill_rect(dab, &[if op == "paint" { 0.0 } else { 1.0 }]);
                    Ok(())
                })
                .unwrap();
                s.hint_damage(dab);
            } else {
                s.execute(op, json!({})).unwrap();
            }
            if edit {
                assert!(damage(&s).unwrap().width() < TILE_SIZE as u32, "the hint stays tighter than a tile");
            } else if !unknown {
                assert!(!damage(&s).unwrap().contains(0, 0), "the mask edit stays local");
            }
            assert_shadow_row_matches(&before, &s, 300, edit || !unknown);
        }
    }
}

/// The damage `note_damage` used to report after a move: both extents of the moved layer.
#[test]
fn a_move_still_damages_both_extents() {
    let mut s = session(1024, 768);
    let r = Rect::new(100, 100, 200, 200);
    let id = layer_with(&mut s, &[(r, [1.0, 0.0, 0.0, 1.0])]);
    let before = doc(&s);
    s.execute("layer.translate", json!({"layer": id.0, "dx": 300, "dy": 50})).unwrap();
    let after = doc(&s);
    let canvas = after.bounds();
    let extents = |d: &Document| photocraft_compose::change_bounds(d.layer(id).unwrap(), canvas).unwrap();
    let both = extents(&before).union(&extents(&after));
    assert_eq!(both, r.union(&r.translate(300, 50)));
    assert_eq!(damage(&s), Some(both));
    assert!(unchanged_outside(&before, &after, both));
}

#[test]
fn set_props_damage_is_unchanged_without_note_damage() {
    let r = Rect::new(100, 100, 200, 200);
    for props in [json!({"opacity": 0.5}), json!({"fill": 0.5}), json!({"blend": "multiply"}), json!({"visible": false})] {
        let mut s = session(1024, 768);
        let id = layer_with(&mut s, &[(r, [1.0, 0.0, 0.0, 0.8])]);
        let before = doc(&s);
        let mut p = props.clone();
        p["layer"] = json!(id.0);
        s.execute("layer.setProps", p).unwrap();
        assert_eq!(damage(&s), Some(r), "{props}");
        assert!(unchanged_outside(&before, &doc(&s), r), "{props}");
    }
}

#[test]
fn a_mask_edit_damages_its_tiles_grown_by_the_feather() {
    let mut s = session(1024, 768);
    let id = full_layer(&mut s);
    let feather = 10.0;
    s.edit("mask", |doc, _| {
        doc.layer_mut(id).unwrap().mask = Some(photocraft_doc::LayerMask { feather, ..photocraft_doc::LayerMask::reveal_all() });
        Ok(())
    })
    .unwrap();
    let before = doc(&s);
    let hole = Rect::new(600, 400, 610, 410);
    s.edit("mask paint", |doc, _| {
        doc.layer_mut(id).unwrap().mask.as_mut().unwrap().surface.fill_rect(hole, &[0.0]);
        Ok(())
    })
    .unwrap();
    let after = doc(&s);
    let d = step_damage(&before, &after).unwrap();
    let grown = photocraft_vector::feather::grow(tiles_of(hole), photocraft_vector::feather::feather_sigma(feather));
    assert_eq!(d, grown.intersect(&after.bounds()));
    assert!(d.contains_rect(&tiles_of(hole)) && d != after.bounds(), "{d:?}");
    assert!(unchanged_outside(&before, &after, d));
}

#[test]
fn tile_damage_grows_by_the_layer_effect_margin() {
    let mut s = session(1024, 768);
    let (a, b) = (Rect::new(50, 50, 150, 150), Rect::new(600, 400, 700, 500));
    let id = layer_with(&mut s, &[(a, [1.0, 0.0, 0.0, 1.0]), (b, [1.0, 0.0, 0.0, 1.0])]);
    s.edit("fx", |doc, _| {
        doc.layer_mut(id).unwrap().effects.items.push(photocraft_doc::Effect::default_drop_shadow());
        Ok(())
    })
    .unwrap();
    let m = photocraft_compose::effects::margin(doc(&s).layer(id).unwrap());
    assert!(m > 0);
    let (before, after) = paint(&mut s, id, Rect::new(640, 440, 660, 460), [0.0, 0.0, 0.0, 0.0]);
    let d = step_damage(&before, &after).unwrap();
    let whole = photocraft_compose::change_bounds(after.layer(id).unwrap(), after.bounds()).unwrap();
    assert_eq!(d, tiles_of(b).inflate(m).intersect(&whole));
    assert!(d.x0 < tiles_of(b).x0 && d.y0 < tiles_of(b).y0, "the shadow reaches past the tile: {d:?}");
    assert!(unchanged_outside(&before, &after, d));
}

#[test]
fn painting_a_clip_base_under_a_styled_clipped_layer_is_covered() {
    let mut s = session(1024, 768);
    let base = layer_with(&mut s, &[(Rect::new(500, 300, 800, 600), [0.0, 1.0, 0.0, 1.0])]);
    let top = full_layer(&mut s);
    s.edit("clip", |doc, _| {
        let l = doc.layer_mut(top).unwrap();
        l.clipped = true;
        l.effects.items.push(photocraft_doc::Effect::default_drop_shadow());
        Ok(())
    })
    .unwrap();
    let (before, after) = paint(&mut s, base, Rect::new(300, 200, 340, 240), [0.0, 0.0, 1.0, 1.0]);
    let d = damage(&s).expect("a bounded base edit");
    assert!(unchanged_outside(&before, &after, d), "the clipped layer changed outside {d:?}");
    let (before, after) = paint(&mut s, base, Rect::new(640, 440, 660, 460), [0.0, 0.0, 0.0, 0.0]);
    let d = damage(&s).expect("a bounded base edit");
    assert!(unchanged_outside(&before, &after, d), "the clipped layer changed outside {d:?}");
    // At a tile's edge too: the clipped layer's shadow is built from its own shape, and the base
    // only masks it pixel by pixel, so a base edit changes nothing past its own tiles.
    let (before, after) = paint(&mut s, base, Rect::new(3 * TILE_SIZE - 6, 440, 3 * TILE_SIZE, 460), [0.0, 0.0, 0.0, 0.0]);
    let d = damage(&s).expect("a bounded base edit");
    assert!(d.x1 <= 3 * TILE_SIZE, "{d:?}");
    assert!(unchanged_outside(&before, &after, d), "the clipped layer changed outside {d:?}");
}

/// #4053: effects laid out over the layer's frame repaint it everywhere when it grows.
#[test]
fn a_frame_spanning_effect_still_redraws_its_whole_frame() {
    use photocraft_doc::{Effect, FxCommon, Gradient};
    let mut s = session(1024, 768);
    let id = layer_with(&mut s, &[(Rect::new(100, 100, 700, 200), [1.0, 0.0, 0.0, 1.0])]);
    s.edit("fx", |doc, _| {
        doc.layer_mut(id).unwrap().effects.items.push(Effect::GradientOverlay {
            common: FxCommon::new(photocraft_doc::BlendMode::Normal, 1.0),
            gradient: Gradient::default(),
            dither: false,
            interpolation: None,
        });
        Ok(())
    })
    .unwrap();
    let (before, after) = paint(&mut s, id, Rect::new(700, 100, 800, 200), [0.0, 1.0, 0.0, 1.0]);
    let d = step_damage(&before, &after).unwrap();
    let extents = |d: &Document| photocraft_compose::change_bounds(d.layer(id).unwrap(), d.bounds()).unwrap();
    let whole = extents(&before).union(&extents(&after));
    assert!(whole.contains_rect(&Rect::new(100, 100, 800, 200)), "{whole:?}");
    assert_eq!(d, whole);
    assert!(unchanged_outside(&before, &after, d));
}

#[test]
fn refreshing_type_layers_damages_only_those_layers() {
    let mut s = session(1500, 1000);
    let one = LayerId(s.execute("type.create", json!({"x": 100, "y": 100, "text": "One", "size": 20})).unwrap()["layer"].as_u64().unwrap());
    let two = LayerId(s.execute("type.create", json!({"x": 1000, "y": 800, "text": "Two", "size": 20})).unwrap()["layer"].as_u64().unwrap());
    let before = doc(&s);
    let busy = s.refresh_type_layers(&[crate::TypeLayerRef { doc: before.id, layer: one, first_snapshot: false }]);
    assert!(busy.is_empty());
    let after = doc(&s);
    let d = damage(&s).expect("a bounded refresh");
    let bounds = |d: &Document, id: LayerId| photocraft_compose::change_bounds(d.layer(id).unwrap(), d.bounds()).unwrap();
    assert!(bounds(&before, one).union(&bounds(&after, one)).contains_rect(&d), "{d:?}");
    assert!(d.intersect(&bounds(&after, two)).is_empty(), "{d:?}");
    assert!(unchanged_outside(&before, &after, d));
}

#[test]
fn a_hint_that_misses_a_changed_tile_is_counted() {
    let mut s = session(1024, 768);
    let id = full_layer(&mut s);
    paint(&mut s, id, Rect::new(600, 400, 620, 420), [1.0, 0.0, 0.0, 1.0]);
    assert_eq!(s.damage_misses, 0);
    s.hint_damage(Rect::new(0, 0, 10, 10));
    assert_eq!(s.damage_misses, 1);
    assert_eq!(damage(&s), Some(Rect::EMPTY));
    // A hint covering the change is not a miss.
    paint(&mut s, id, Rect::new(600, 400, 620, 420), [0.0, 1.0, 0.0, 1.0]);
    s.hint_damage(Rect::new(600, 400, 620, 420));
    assert_eq!(s.damage_misses, 1);
    assert_eq!(damage(&s), Some(Rect::new(600, 400, 620, 420)));
}

// PR C (#9329): damage spans a command, not a revision.

/// The damage since the command began: measured from the revision before it, bounded, and
/// covering every pixel the command changed.
fn command_damage(s: &mut Session, cmd: &str, p: serde_json::Value) -> (std::sync::Arc<Document>, Rect) {
    let (before, rev) = (doc(s), s.active().unwrap().revision);
    s.execute(cmd, p).unwrap_or_else(|e| panic!("{cmd}: {e}"));
    let st = s.active().unwrap();
    assert!(st.revision - rev >= 2, "{cmd}: several revisions ({} → {})", rev, st.revision);
    assert_eq!(st.damage_from(), rev, "{cmd}: measured from before the command");
    let d = st.last_damage.unwrap_or_else(|| panic!("{cmd}: bounded damage"));
    assert!(unchanged_outside(&before, &st.doc, d), "{cmd}: pixels changed outside {d:?}");
    (before, d)
}

#[test]
fn paste_into_reports_damage_since_the_command_began() {
    let mut s = session(1024, 768);
    layer_with(&mut s, &[(Rect::new(0, 0, 1024, 768), [0.2, 0.4, 0.6, 1.0]), (Rect::new(40, 40, 120, 120), [0.9, 0.1, 0.1, 1.0])]);
    s.execute("select.rect", json!({"x": 40, "y": 40, "width": 100, "height": 100})).unwrap();
    s.execute("edit.copy", json!({})).unwrap();
    s.execute("select.rect", json!({"x": 700, "y": 500, "width": 120, "height": 90})).unwrap();
    let (_, d) = command_damage(&mut s, "edit.pasteSpecial.pasteInto", json!({}));
    assert!(!d.intersect(&Rect::new(700, 500, 820, 590)).is_empty(), "the pasted area: {d:?}");
    assert!(u64::from(d.width()) * u64::from(d.height()) * 4 < 1024 * 768, "the pasted area, not the canvas: {d:?}");
}

/// A pattern that an existing layer refers to (here a fill layer whose pattern was missing)
/// changes that layer's pixels when it is added: not bounded by the tile diff.
#[test]
fn a_new_pattern_a_layer_refers_to_is_unbounded() {
    let mut s = session(400, 300);
    s.execute("layer.newFillLayer.pattern", json!({"pattern": "Checkerboard"})).unwrap();
    // Without its pixel cache, so both sides render the fill from the library.
    let mut with = (*doc(&s)).clone();
    with.layers.iter_mut().for_each(|l| l.fill_cache = None);
    let mut without = with.clone();
    without.patterns.clear();
    assert!(!same_pixels(&without, &with), "the fill layer draws only with its pattern");
    assert_eq!(step_damage(&without, &with), None);
    // Unchanged libraries, and an unreferenced addition, stay pixel-equal.
    assert_eq!(step_damage(&with, &with), Some(Rect::EMPTY));
    let plain = doc(&session(400, 300));
    let mut more = (*plain).clone();
    more.patterns = with.patterns.clone();
    assert_eq!(step_damage(&plain, &more), Some(Rect::EMPTY));
    assert!(unchanged_outside(&plain, &more, Rect::EMPTY));
}

/// An appended pattern sharing its name with one a layer already resolves by id loses to that id
/// match (`pattern::find` tries ids first), so the layer draws as before: bounded, not a whole
/// redraw. A cross-document layer copy can bring such a pattern along.
#[test]
fn a_same_named_new_pattern_a_reference_still_resolves_past_is_bounded() {
    let mut s = session(400, 300);
    s.execute("layer.newFillLayer.pattern", json!({"pattern": "Checkerboard"})).unwrap();
    let mut with = (*doc(&s)).clone();
    with.layers.iter_mut().for_each(|l| l.fill_cache = None);
    let refers_by_id = with.layers.iter().any(|l| matches!(&l.content, LayerContent::Fill(photocraft_doc::Fill::Pattern { id, .. }) if !id.is_empty()));
    assert!(refers_by_id, "the fill layer refers to its pattern by id");
    let mut twin = with.patterns[0].clone();
    twin.id = "another-id".into();
    twin.surface.fill_rect(Rect::new(0, 0, twin.width as i32, twin.height as i32), &[1.0, 0.0, 1.0, 1.0]);
    let mut more = with.clone();
    more.patterns.push(twin);
    assert_eq!(step_damage(&with, &more), Some(Rect::EMPTY));
    assert!(unchanged_outside(&with, &more, Rect::EMPTY));
}

#[test]
fn a_failed_compound_reports_no_change() {
    let mut s = session(600, 400);
    let id = layer_with(&mut s, &[(Rect::new(0, 0, 50, 50), [1.0, 0.0, 0.0, 1.0])]);
    let (before, rev) = (doc(&s), s.active().unwrap().revision);
    let r: Result<()> = crate::analysis_cmds::compound(&mut s, "Both", |s| {
        paint(s, id, Rect::new(300, 200, 340, 240), [0.0, 1.0, 0.0, 1.0]);
        paint(s, id, Rect::new(10, 300, 40, 340), [0.0, 0.0, 1.0, 1.0]);
        Err(EngineError::Other("the second step failed".into()))
    });
    assert!(r.is_err());
    // What `Session::dispatch` does after any inline command.
    s.note_command_damage("test.compound", &before, rev);
    let st = s.active().unwrap();
    assert!(same_pixels(&before, &st.doc), "rolled back");
    assert_eq!((st.damage_from(), st.last_damage), (rev, Some(Rect::EMPTY)), "nothing changed since it began");
    assert_eq!(s.whole_redraws, 0);
}

#[test]
fn whole_document_redraws_of_small_edits_are_counted() {
    let mut s = session(1000, 1000);
    let id = layer_with(&mut s, &[(Rect::new(0, 0, 1000, 1000), [0.2, 0.4, 0.6, 1.0])]);
    // A synthetic command that paints 1 % and reports "everything".
    let rev = s.active().unwrap().revision;
    let (before, _) = paint(&mut s, id, Rect::new(10, 10, 110, 110), [1.0, 0.0, 0.0, 1.0]);
    s.active_mut().unwrap().last_damage = None;
    s.note_command_damage("test.wholeRedraw", &before, rev);
    assert_eq!(s.whole_redraws, 1);
    // A canvas-size change really does redraw everything: not counted.
    s.execute("image.canvasSize", json!({"width": 1200, "height": 900})).unwrap();
    assert_eq!(s.active().unwrap().last_damage, None);
    assert_eq!(s.whole_redraws, 1);
}
