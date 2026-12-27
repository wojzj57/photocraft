//! Four-edge group feather short-plane blur, in its own process away from the
//! shared mask cache's other unit tests.

use std::sync::Arc;

use photocraft_compose::masks::feather_sigma;
use photocraft_doc::vector::{Path, Subpath, VectorMask};
use photocraft_doc::{Layer, Rect};
use photocraft_geom::TILE_SIZE;
use photocraft_rgb8::masks::GroupFeather;
use photocraft_vector::feather::{gaussian, path_area};

/// The private 1px-feather read radius used by compose::extents::mask_vals.
fn reach(sigma: f32) -> usize {
    if (sigma * sigma - 7.0 / 6.0).abs() < 1e-4 { 3 } else { 0 }
}

/// A short-plane blur used for a four-edge rectangle must leave the corrected
/// border and the ordinary interior exactly as two full-plane blurs do, for
/// fractional edges, inverted masks, narrow documents and tile-crossing sizes.
#[test]
fn short_plane_four_edge_feather_matches_full_plane_blurs() {
    let radius = reach(feather_sigma(1.0)) as i32;
    let mut checked = 0;
    // The original 70 cases, plus one that crosses the tile boundary on both
    // axes: 258×260 spans four tiles with a fractional margin.
    let sizes = [(7, 5), (16, 16), (23, 19), (64, 64), (65, 65), (128, 77), (91, 91), (258, 260)];
    for (w, h) in sizes {
        for margin in [0.125, 0.25, 0.375, 0.5, 2.0] {
            for inverted in [false, true] {
                let canvas = Rect::new(0, 0, w, h);
                let (l, t, r, b) = (margin, margin, f64::from(w) - margin, f64::from(h) - margin);
                let mut path = Path::new(vec![Subpath::polygon(&[(l, t), (r, t), (r, b), (l, b)])]);
                path.inverted = inverted;
                // Each case gets its own key, so no shared cache state is
                // cleared and a cold build is exercised every time.
                let mut group = Layer::group(format!("edges {w}x{h} {margin} {inverted}"), vec![]);
                group.vector_mask = Some(VectorMask { feather: 1.0, ..VectorMask::new(path) });
                let feather = GroupFeather::new(&group, canvas, true, feather_sigma, reach, path_area);
                assert!(feather.is_some(), "an expected four-edge case was skipped: {w}x{h} margin {margin} inverted {inverted}");
                // Independent full-plane references: the padded plane for the
                // border, the ordinary plane for the interior.
                let sigma = feather_sigma(1.0);
                let area = path_area(&group.vector_mask.as_ref().unwrap().path, sigma).intersect(&canvas);
                let read = Rect::new(area.x0 - 1, area.y0 - 1, area.x1 + 1, area.y1 + 1);
                let outside = if inverted { 1.0 } else { 0.0 };
                let compiled = photocraft_vector::CompiledVectorMask::new(group.vector_mask.as_ref().unwrap());
                let mut padded = compiled.render_sequential(Rect::from_xywh(area.x0, area.y0, read.width(), read.height()));
                let (stride, rows) = (read.width() as usize, read.height() as usize);
                let (aw, ah) = (area.width() as usize, area.height() as usize);
                for row in (0..ah).rev() {
                    let start = (row + 1) * stride + 1;
                    padded.copy_within(row * stride..row * stride + aw, start);
                    padded[start - 1] = outside;
                    padded[start + aw..(row + 2) * stride].fill(outside);
                }
                padded[..stride].fill(outside);
                padded[(ah + 1) * stride..].fill(outside);
                gaussian(&mut padded, stride, rows, sigma);
                let mut ordinary = compiled.render_sequential(area);
                gaussian(&mut ordinary, aw, ah, sigma);
                let inner = Rect::new(area.x0 + radius, area.y0 + radius, area.x1 - radius, area.y1 - radius);
                let result =
                    feather.unwrap().surface(photocraft_vector::CompiledVectorMask::new, photocraft_vector::CompiledVectorMask::render_sequential, gaussian);
                let got = result.read_region(canvas);
                for (i, &v) in got.iter().enumerate() {
                    let x = i as i32 % w;
                    let y = i as i32 / w;
                    let want = if inner.contains(x, y) {
                        ordinary[y.abs_diff(area.y0) as usize * aw + x.abs_diff(area.x0) as usize]
                    } else {
                        padded[(y.abs_diff(read.y0) as usize) * stride + x.abs_diff(read.x0) as usize]
                    };
                    let q = (want.clamp(0.0, 1.0) * f32::from(u16::MAX) + 0.5) as u16;
                    assert_eq!(v.to_bits(), (f32::from(q) / f32::from(u16::MAX)).to_bits(), "{w}x{h} margin {margin} inverted {inverted} at ({x},{y})");
                }
                assert!(canvas.contains_rect(&result.content_bounds()));
                // A four-tile case must actually write on both sides of each
                // 256 boundary; check the tile coordinates and count before
                // comparing Arc identities, so an empty zip cannot pass.
                if w > TILE_SIZE && h > TILE_SIZE {
                    let coords: Vec<_> = result.tiles().map(|(c, _)| (c.tx, c.ty)).collect();
                    assert_eq!(coords.len(), 4, "four tiles written: {w}x{h} {margin} {inverted}");
                    assert!(
                        coords.contains(&(0, 0)) && coords.contains(&(1, 0)) && coords.contains(&(0, 1)) && coords.contains(&(1, 1)),
                        "both axes cross: {coords:?}"
                    );
                }
                let warm = GroupFeather::new(&group, canvas, true, feather_sigma, reach, path_area).unwrap().surface(
                    photocraft_vector::CompiledVectorMask::new,
                    photocraft_vector::CompiledVectorMask::render_sequential,
                    gaussian,
                );
                let cold: Vec<_> = result.tiles().map(|(c, t)| (*c, Arc::clone(t))).collect();
                let hot: Vec<_> = warm.tiles().map(|(c, t)| (*c, Arc::clone(t))).collect();
                assert!(!cold.is_empty(), "no cold tiles: {w}x{h} {margin} {inverted}");
                assert_eq!(cold.len(), hot.len(), "cold/hot tile counts differ: {w}x{h} {margin} {inverted}");
                assert!(cold.iter().zip(&hot).all(|((c, a), (d, b))| c == d && Arc::ptr_eq(a, b)), "cached surface changed: {w}x{h} {margin} {inverted}");
                checked += 1;
            }
        }
    }
    assert!(checked > 40, "not enough four-edge cases exercised: {checked}");
}
