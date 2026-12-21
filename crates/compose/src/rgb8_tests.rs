//! Focused RGB8 (8-bit RGB) byte-exact layer compositing cases.
//!
//! The expected bytes come from the measured Photoshop 26.11.6 rules (the business evidence):
//! effective coverage `Q(alpha × opacity / 255)`, blend colour rounded for Soft Light / Overlay,
//! then `Q(b + (q − b) × c / 255)` per layer over an opaque, byte-aligned backdrop (Q rounds half
//! up). These tests use only synthetic inputs; they check the byte values, the floating-point
//! fallbacks that must not change, and that the row fast path and the buffer path agree.

use super::*;
use crate::composite::blend_layer_rgb8;
use crate::pattern;
use crate::psblend;
use photocraft_color::{ColorMode, PixelFormat, SampleType};
use photocraft_doc::{Adjustment, Document, Layer, LayerContent, LayerMask};
use photocraft_geom::Size;

fn rgb8_doc(w: u32, h: u32) -> Document {
    Document::new("rgb8", Size::new(w, h), ColorMode::Rgb, SampleType::U8)
}

fn rgba8(v: [u8; 4]) -> [f32; 4] {
    [f32::from(v[0]) / 255.0, f32::from(v[1]) / 255.0, f32::from(v[2]) / 255.0, f32::from(v[3]) / 255.0]
}

fn raster_row(name: &str, w: i32, f: impl Fn(usize) -> [u8; 4]) -> Layer {
    let mut l = Layer::raster(name, PixelFormat::RGBA8);
    let s = l.surface_mut().unwrap();
    for x in 0..w {
        s.write_pixel(x, 0, &rgba8(f(x as usize)));
    }
    l
}

fn out_bytes(buf: &Buffer) -> Vec<[u8; 4]> {
    buf.to_rgba8().pixels.as_chunks::<4>().0.iter().map(|p| [p[0], p[1], p[2], p[3]]).collect()
}

fn bits(p: [f32; 4]) -> [u32; 4] {
    p.map(|v| if v.is_nan() { u32::MAX } else { v.to_bits() })
}

fn mask_with(w: i32, h: i32, v: impl Fn(usize, usize) -> u8) -> LayerMask {
    let mut m = LayerMask::reveal_all();
    for y in 0..h {
        for x in 0..w {
            m.surface.write_pixel(x, y, &[f32::from(v(x as usize, y as usize)) / 255.0]);
        }
    }
    m
}

// ---- Evidence witnesses ----

/// Photoshop evidence (bottom panel): backdrop 51, Normal 28 at opacity 222/255 → 31 (float 30.976),
/// then white Overlay at alpha 70/255 → 40 (float 39.48; the float path exported 39).
#[test]
fn normal_overlay_chain_rounds_each_layer() {
    for w in [1u32, 7, 13, 19, 256, 257] {
        let mut d = rgb8_doc(w, 1);
        d.layers.push(raster_row("bg", w as i32, |_| [51, 51, 51, 255]));
        let mut mid = raster_row("mid", w as i32, |_| [28, 28, 28, 255]);
        mid.opacity = 222.0 / 255.0;
        mid.mask = Some(LayerMask::reveal_all());
        d.layers.push(mid);
        let mut ov = raster_row("ov", w as i32, |_| [255, 255, 255, 70]);
        ov.blend = BlendMode::Overlay;
        d.layers.push(ov);
        for tile in [1, 8, 17, 256] {
            let buf = render_tiled(&d, d.bounds(), tile);
            assert_eq!(out_bytes(&buf), vec![[40, 40, 40, 255]; w as usize], "w={w} tile={tile}");
        }
    }
}

/// Photoshop evidence (top band): backdrop (73, 81, 84), Soft Light (11, 13, 11) at full coverage →
/// (25, 32, 33); the float path gave (25, 31, 33).
#[test]
fn soft_light_matches_photoshop_bytes() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [73, 81, 84, 255]));
    let mut top = raster_row("soft", 1, |_| [11, 13, 11, 255]);
    top.blend = BlendMode::SoftLight;
    d.layers.push(top);
    assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [25, 32, 33, 255]);
}

// ---- Independently generated tables (byte rules, no filtering by output) ----

const SOFT_B: [u8; 15] = [0, 1, 2, 15, 63, 64, 65, 100, 127, 128, 129, 187, 200, 254, 255];
const SOFT_S: [u8; 10] = [0, 1, 63, 64, 127, 128, 129, 200, 254, 255];
#[rustfmt::skip]
const SOFT_TABLE: [[u8; 10]; 15] = [
    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    [0, 0, 0, 1, 1, 1, 1, 3, 4, 4],
    [0, 0, 1, 1, 2, 2, 2, 5, 8, 8],
    [1, 1, 8, 8, 15, 15, 15, 35, 50, 50],
    [16, 16, 39, 40, 63, 63, 64, 99, 126, 127],
    [16, 16, 40, 40, 64, 64, 65, 100, 127, 128],
    [17, 17, 41, 41, 65, 65, 66, 101, 128, 129],
    [39, 39, 69, 70, 100, 100, 100, 134, 159, 160],
    [63, 64, 95, 95, 127, 127, 127, 157, 179, 180],
    [64, 65, 96, 96, 128, 128, 128, 158, 180, 181],
    [65, 66, 97, 97, 129, 129, 129, 158, 180, 181],
    [137, 137, 162, 162, 187, 187, 187, 205, 218, 218],
    [157, 157, 178, 179, 200, 200, 200, 215, 226, 226],
    [253, 253, 253, 254, 254, 254, 254, 254, 254, 254],
    [255, 255, 255, 255, 255, 255, 255, 255, 255, 255],
];

#[rustfmt::skip]
const OVERLAY_TABLE: [[u8; 10]; 15] = [
    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    [0, 0, 0, 1, 1, 1, 1, 2, 2, 2],
    [0, 0, 1, 1, 2, 2, 2, 3, 4, 4],
    [0, 0, 7, 8, 15, 15, 15, 24, 30, 30],
    [0, 0, 31, 32, 63, 63, 64, 99, 126, 126],
    [0, 1, 32, 32, 64, 64, 65, 100, 127, 128],
    [0, 1, 32, 33, 65, 65, 66, 102, 129, 130],
    [0, 1, 49, 50, 100, 100, 101, 157, 199, 200],
    [0, 1, 63, 64, 127, 127, 128, 199, 253, 254],
    [1, 2, 64, 65, 128, 128, 129, 200, 254, 255],
    [3, 4, 65, 66, 129, 129, 130, 201, 254, 255],
    [119, 120, 153, 153, 187, 187, 188, 226, 254, 255],
    [145, 145, 172, 173, 200, 200, 201, 231, 255, 255],
    [253, 253, 253, 254, 254, 254, 254, 255, 255, 255],
    [255, 255, 255, 255, 255, 255, 255, 255, 255, 255],
];

#[rustfmt::skip]
const EXCLUSION_TABLE: [[u8; 10]; 15] = [
    [0, 1, 63, 64, 127, 128, 129, 200, 254, 255],
    [1, 2, 64, 65, 128, 127, 128, 199, 253, 254],
    [2, 3, 65, 64, 127, 128, 129, 198, 252, 253],
    [15, 16, 70, 71, 128, 127, 128, 191, 239, 240],
    [63, 64, 94, 95, 128, 127, 128, 165, 191, 192],
    [64, 65, 95, 96, 127, 128, 129, 164, 190, 191],
    [65, 66, 96, 97, 128, 127, 128, 163, 189, 190],
    [100, 101, 113, 114, 127, 128, 127, 144, 154, 155],
    [127, 128, 128, 127, 128, 127, 128, 127, 127, 128],
    [128, 127, 127, 128, 127, 128, 127, 128, 128, 127],
    [129, 128, 128, 129, 128, 127, 128, 127, 127, 126],
    [187, 186, 158, 157, 128, 127, 126, 93, 69, 68],
    [200, 199, 165, 164, 127, 128, 127, 86, 56, 55],
    [254, 253, 191, 190, 127, 128, 127, 56, 2, 1],
    [255, 254, 192, 191, 128, 127, 126, 55, 1, 0],
];

fn blend_table_test(mode: BlendMode, table: &[[u8; 10]; 15]) {
    for (bi, b) in SOFT_B.iter().enumerate() {
        let mut d = rgb8_doc(SOFT_S.len() as u32, 1);
        d.layers.push(raster_row("bg", SOFT_S.len() as i32, |_| [*b, *b, *b, 255]));
        let mut top = raster_row("top", SOFT_S.len() as i32, |x| {
            let s = SOFT_S[x];
            [s, s, s, 255]
        });
        top.blend = mode;
        d.layers.push(top);
        let got = out_bytes(&render(&d, d.bounds()));
        for (si, s) in SOFT_S.iter().enumerate() {
            let want = table[bi][si];
            assert_eq!(got[si], [want, want, want, 255], "{mode:?} b={b} s={s}");
        }
    }
}

#[test]
fn soft_light_table() {
    blend_table_test(BlendMode::SoftLight, &SOFT_TABLE);
}

#[test]
fn overlay_table() {
    blend_table_test(BlendMode::Overlay, &OVERLAY_TABLE);
}

#[test]
fn exclusion_table() {
    blend_table_test(BlendMode::Exclusion, &EXCLUSION_TABLE);
}

/// Normal over an opaque backdrop: coverage byte = Q(mask × opacity / 255), then Q(b + (s − b)·c/255).
#[test]
fn normal_mask_and_opacity_round_effective_coverage() {
    let cases: [(u8, u8, u8, u8, u8); 12] = [
        (51, 28, 255, 222, 31),
        (51, 255, 128, 222, 140),
        (200, 40, 100, 163, 160),
        (34, 255, 211, 222, 193),
        (51, 28, 129, 255, 39),
        (10, 250, 127, 64, 40),
        (240, 15, 200, 254, 64),
        (0, 255, 128, 128, 64),
        (255, 0, 128, 128, 191),
        (77, 199, 33, 99, 83),
        (180, 60, 255, 1, 180),
        (12, 240, 254, 2, 14),
    ];
    for (b, s, m, o, want) in cases {
        let mut d = rgb8_doc(1, 1);
        d.layers.push(raster_row("bg", 1, |_| [b, b, b, 255]));
        let mut l = raster_row("top", 1, |_| [s, s, s, 255]);
        l.opacity = f32::from(o) / 255.0;
        l.mask = Some(mask_with(1, 1, |_, _| m));
        d.layers.push(l);
        assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [want, want, want, 255], "b={b} s={s} m={m} o={o}");
    }
}

/// Partial source alpha (no mask) with Overlay, Exclusion and Soft Light; coverage byte = alpha.
#[test]
fn partial_source_alpha_covers_with_alpha_byte() {
    let cases: [(BlendMode, u8, u8, u8, u8); 13] = [
        (BlendMode::Overlay, 51, 255, 70, 65),
        (BlendMode::Overlay, 31, 255, 70, 40),
        (BlendMode::Overlay, 200, 64, 128, 186),
        (BlendMode::Overlay, 128, 128, 1, 128),
        (BlendMode::Overlay, 127, 129, 254, 128),
        (BlendMode::Exclusion, 51, 255, 70, 93),
        (BlendMode::Exclusion, 31, 255, 70, 84),
        (BlendMode::Exclusion, 200, 64, 128, 182),
        (BlendMode::Exclusion, 128, 128, 1, 128),
        (BlendMode::Exclusion, 127, 129, 254, 128),
        (BlendMode::SoftLight, 51, 255, 70, 68),
        (BlendMode::SoftLight, 73, 11, 128, 49),
        (BlendMode::SoftLight, 64, 128, 1, 64),
    ];
    for (mode, b, s, a, want) in cases {
        let mut d = rgb8_doc(1, 1);
        d.layers.push(raster_row("bg", 1, |_| [b, b, b, 255]));
        let mut top = raster_row("top", 1, |_| [s, s, s, a]);
        top.blend = mode;
        d.layers.push(top);
        assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [want, want, want, 255], "{mode:?} b={b} s={s} a={a}");
    }
}

/// Partial mask coverage on the soft-light layers (alpha 255): coverage = Q(mask × opacity / 255),
/// blend colour rounded, then covered: Q(b + (q − b)·c/255).
#[test]
fn soft_light_mask_coverage_rounds_colour_then_coverage() {
    let cases: [(u8, u8, u8, u8, u8); 6] =
        [(73, 11, 255, 255, 25), (73, 11, 128, 255, 49), (73, 11, 64, 255, 61), (200, 128, 222, 255, 200), (64, 128, 255, 128, 64), (63, 129, 255, 128, 64)];
    for (b, s, m, o, want) in cases {
        let mut d = rgb8_doc(1, 1);
        d.layers.push(raster_row("bg", 1, |_| [b, b, b, 255]));
        let mut top = raster_row("top", 1, |_| [s, s, s, 255]);
        top.blend = BlendMode::SoftLight;
        top.opacity = f32::from(o) / 255.0;
        top.mask = Some(mask_with(1, 1, |_, _| m));
        d.layers.push(top);
        assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [want, want, want, 255], "b={b} s={s} m={m} o={o}");
    }
}

/// A wider synthetic RGB8 document against an independent reference of the measured byte rules,
/// rendered at several tile sizes and rect widths (non-vector-lane row tails, tile seams).
#[test]
fn synthetic_chain_matches_independent_byte_reference_across_tiles() {
    fn q(n: u32) -> u8 {
        ((2 * n + 255) / 510) as u8
    }
    fn soft(b: u8, s: u8) -> u8 {
        let n: i64 = if s < 128 {
            255 * i64::from(b) + (i64::from(b) - i64::from(q(u32::from(b) * u32::from(b)))) * (2 * i64::from(s) - 255)
        } else {
            let x = f64::from(b) / 255.0;
            let d = if x <= 0.25 { ((16.0 * x - 12.0) * x + 4.0) * x } else { x.sqrt() };
            let db = (d * 255.0 + 0.5).floor() as i64;
            255 * i64::from(b) + (db - i64::from(b)) * (2 * i64::from(s) - 256)
        };
        ((2 * n + 255) / 510) as u8
    }
    fn overlay(b: u8, s: u8) -> u8 {
        if b < 128 { q(2 * u32::from(b) * u32::from(s)) } else { q(65025 - 2 * u32::from(255 - b) * u32::from(255 - s)) }
    }
    fn exclusion(b: u8, s: u8) -> u8 {
        (i32::from(b) + i32::from(s) - 2 * i32::from(q(u32::from(b) * u32::from(s)))) as u8
    }
    fn mix(b: u8, qq: u8, c: u8) -> u8 {
        q(u32::from(b) * u32::from(255 - c) + u32::from(qq) * u32::from(c))
    }
    let (w, h) = (37usize, 5usize);
    let mut d = rgb8_doc(w as u32, h as u32);
    let mut rng = 12345u32;
    let mut next = move || {
        rng ^= rng << 13;
        rng ^= rng >> 17;
        rng ^= rng << 5;
        rng
    };
    let mut vec3 = |n: usize| -> Vec<[u8; 3]> {
        (0..n)
            .map(|_| {
                let v = next();
                [v as u8, (v >> 8) as u8, (v >> 16) as u8]
            })
            .collect()
    };
    let bg = vec3(w * h);
    let src1 = vec3(w * h);
    let mask1: Vec<u8> = (0..w * h).map(|i| [0u8, 1, 64, 127, 128, 129, 200, 254, 255][i % 9]).collect();
    let src2 = vec3(w * h);
    let alpha2: Vec<u8> = (0..w * h).map(|i| [0u8, 1, 70, 127, 128, 200, 254, 255][i % 8]).collect();
    let src3 = vec3(w * h);
    let alpha3: Vec<u8> = (0..w * h).map(|i| [0u8, 1, 64, 128, 192, 255][i % 6]).collect();
    let src4 = vec3(w * h);
    let mask4: Vec<u8> = (0..w * h).map(|i| [0u8, 1, 33, 128, 222, 254, 255][i % 7]).collect();
    let layer = |name: &str, src: &[[u8; 3]], alpha: &[u8], mask: Option<&[u8]>| {
        let mut l = Layer::raster(name, PixelFormat::RGBA8);
        let s = l.surface_mut().unwrap();
        for y in 0..h as i32 {
            for x in 0..w as i32 {
                let i = y as usize * w + x as usize;
                s.write_pixel(x, y, &rgba8([src[i][0], src[i][1], src[i][2], alpha[i]]));
            }
        }
        if let Some(mm) = mask {
            let mut lm = LayerMask::reveal_all();
            for y in 0..h as i32 {
                for x in 0..w as i32 {
                    lm.surface.write_pixel(x, y, &[f32::from(mm[y as usize * w + x as usize]) / 255.0]);
                }
            }
            l.mask = Some(lm);
        }
        l
    };
    d.layers.push(layer("bg", &bg, &vec![255u8; w * h], None));
    let mut l1 = layer("soft1", &src1, &vec![255u8; w * h], Some(&mask1));
    l1.blend = BlendMode::SoftLight;
    l1.opacity = 222.0 / 255.0;
    d.layers.push(l1);
    let mut l2 = layer("over", &src2, &alpha2, None);
    l2.blend = BlendMode::Overlay;
    d.layers.push(l2);
    let mut l3 = layer("excl", &src3, &alpha3, None);
    l3.blend = BlendMode::Exclusion;
    d.layers.push(l3);
    let mut l4 = layer("norm", &src4, &vec![255u8; w * h], Some(&mask4));
    l4.opacity = 163.0 / 255.0;
    d.layers.push(l4);

    let mut want = vec![[0u8; 4]; w * h];
    for i in 0..w * h {
        let mut out = bg[i];
        let c1 = q(u32::from(mask1[i]) * 222);
        for ch in 0..3 {
            let qq = soft(out[ch], src1[i][ch]);
            out[ch] = mix(out[ch], qq, c1);
        }
        for ch in 0..3 {
            let qq = overlay(out[ch], src2[i][ch]);
            out[ch] = mix(out[ch], qq, alpha2[i]);
        }
        for ch in 0..3 {
            let qq = exclusion(out[ch], src3[i][ch]);
            out[ch] = mix(out[ch], qq, alpha3[i]);
        }
        let c4 = q(u32::from(mask4[i]) * 163);
        for ch in 0..3 {
            out[ch] = mix(out[ch], src4[i][ch], c4);
        }
        want[i] = [out[0], out[1], out[2], 255];
    }
    for tile in [1, 2, 3, 5, 7, 8, 9, 16, 17, 37, 256] {
        let got = out_bytes(&render_tiled(&d, d.bounds(), tile));
        assert_eq!(got, want, "tile={tile}");
    }
}

// ---- Negative guards: the float path's original semantics stay ----

/// A half-transparent backdrop never takes the byte path; the float normal mix is bit-identical.
#[test]
fn half_transparent_backdrop_keeps_float_mix() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [200, 200, 200, 128]));
    let mut top = raster_row("top", 1, |_| [100, 100, 100, 255]);
    top.opacity = 163.0 / 255.0;
    top.mask = Some(LayerMask::reveal_all());
    d.layers.push(top);
    let got = render(&d, d.bounds()).px[0];
    let b0 = psblend::composite_normal_rgb([0.0; 4], rgba8([200, 200, 200, 128]), 1.0);
    let want = psblend::composite_normal_rgb(b0, rgba8([100, 100, 100, 255]), 163.0 / 255.0);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");
    assert!(got[3] < 1.0);
}

/// A fractional (non-byte) backdrop after an unsupported mode keeps the float path for the next layer.
#[test]
fn fractional_backdrop_keeps_float_mix() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [128, 128, 128, 255]));
    let mut mul = raster_row("mul", 1, |_| [128, 128, 128, 255]);
    mul.blend = BlendMode::Multiply;
    d.layers.push(mul);
    let mut top = raster_row("top", 1, |_| [255, 255, 255, 255]);
    top.opacity = 128.0 / 255.0;
    d.layers.push(top);
    let got = render(&d, d.bounds()).px[0];
    let after_mul = psblend::composite_gamma(BlendMode::Multiply, rgba8([128, 128, 128, 255]), rgba8([128, 128, 128, 255]), 1.0, 1.0);
    let want = psblend::composite_normal_rgb(after_mul, rgba8([255, 255, 255, 255]), 128.0 / 255.0);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");
    // The backdrop before the top layer is not a byte at all.
    assert!((after_mul[0] * 255.0 - (after_mul[0] * 255.0).round()).abs() > 0.05);
}

/// Source alpha and mask both partial at the same pixel: no byte path (float mix).
#[test]
fn partial_alpha_and_partial_mask_keep_float_mix() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [51, 51, 51, 255]));
    let mut top = raster_row("top", 1, |_| [28, 28, 28, 128]);
    top.mask = Some(mask_with(1, 1, |_, _| 128));
    d.layers.push(top);
    let got = render(&d, d.bounds()).px[0];
    let a = (128.0f32 / 255.0) * (128.0f32 / 255.0);
    let want = psblend::composite_normal_rgb(rgba8([51, 51, 51, 255]), [28.0 / 255.0, 28.0 / 255.0, 28.0 / 255.0, a], 1.0);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");
}

/// 32-bit float documents keep the float path: the witness chain stays at the float result.
#[test]
fn float_document_keeps_float_chain() {
    let mut d = Document::new("f32", Size::new(1, 1), ColorMode::Rgb, SampleType::F32);
    let mut bg = Layer::raster("bg", PixelFormat::RGBA32F);
    bg.surface_mut().unwrap().write_pixel(0, 0, &rgba8([51, 51, 51, 255]));
    d.layers.push(bg);
    let mut mid = Layer::raster("mid", PixelFormat::RGBA32F);
    mid.surface_mut().unwrap().write_pixel(0, 0, &rgba8([28, 28, 28, 255]));
    mid.opacity = 222.0 / 255.0;
    d.layers.push(mid);
    let mut ov = Layer::raster("ov", PixelFormat::RGBA32F);
    ov.surface_mut().unwrap().write_pixel(0, 0, &rgba8([255, 255, 255, 70]));
    ov.blend = BlendMode::Overlay;
    d.layers.push(ov);
    let rendered = render(&d, d.bounds());
    let got = rendered.px[0];
    let f = psblend::composite_normal_rgb(rgba8([51, 51, 51, 255]), rgba8([28, 28, 28, 255]), 222.0 / 255.0);
    let want = psblend::composite_gamma(BlendMode::Overlay, f, rgba8([255, 255, 255, 70]), 1.0, 1.0);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");
    assert_eq!(out_bytes(&rendered)[0], [39, 39, 39, 255]);
}

/// 16-bit documents keep the float path, too.
#[test]
fn sixteen_bit_document_keeps_float_result() {
    let mut d = Document::new("u16", Size::new(1, 1), ColorMode::Rgb, SampleType::U16);
    for (i, (c, mode, op)) in [
        ([51u8, 51, 51, 255], BlendMode::Normal, 1.0f32),
        ([28, 28, 28, 255], BlendMode::Normal, 222.0 / 255.0),
        ([255, 255, 255, 70], BlendMode::Overlay, 1.0),
    ]
    .into_iter()
    .enumerate()
    {
        let mut l = Layer::raster(format!("l{i}"), PixelFormat::RGBA16);
        l.surface_mut().unwrap().write_pixel(0, 0, &c.map(|v| f32::from(v) / 255.0));
        l.blend = mode;
        l.opacity = op;
        d.layers.push(l);
    }
    assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [39, 39, 39, 255]);
}

/// Lab documents keep their CIELAB Normal mixing.
#[test]
fn lab_document_keeps_lab_mix() {
    let mut d = Document::new("lab", Size::new(1, 1), ColorMode::Lab, SampleType::U8);
    for (i, (c, mode, op)) in [
        ([51u8, 51, 51, 255], BlendMode::Normal, 1.0f32),
        ([28, 28, 28, 255], BlendMode::Normal, 222.0 / 255.0),
        ([255, 255, 255, 70], BlendMode::Overlay, 1.0),
    ]
    .into_iter()
    .enumerate()
    {
        let mut l = Layer::raster(format!("l{i}"), PixelFormat::RGBA8);
        l.surface_mut().unwrap().write_pixel(0, 0, &c.map(|v| f32::from(v) / 255.0));
        l.blend = mode;
        l.opacity = op;
        d.layers.push(l);
    }
    let got = render(&d, d.bounds()).px[0];
    let want = psblend::with_lab_mix(true, || {
        let f = psblend::composite(BlendMode::Normal, rgba8([51, 51, 51, 255]), rgba8([28, 28, 28, 255]), 222.0 / 255.0);
        psblend::composite(BlendMode::Overlay, f, rgba8([255, 255, 255, 70]), 1.0)
    });
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");
}

/// Partial Fill (below 100 %) keeps the float path for ordinary and special-eight modes.
#[test]
fn partial_fill_keeps_float_path() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [51, 51, 51, 255]));
    let mut top = raster_row("top", 1, |_| [28, 28, 28, 255]);
    top.opacity = 222.0 / 255.0;
    top.fill_opacity = 0.5;
    d.layers.push(top);
    let got = render(&d, d.bounds()).px[0];
    let want = psblend::composite_normal_rgb(rgba8([51, 51, 51, 255]), rgba8([28, 28, 28, 255]), (222.0 / 255.0) * 0.5);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");

    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [51, 51, 51, 255]));
    let mut top = raster_row("top", 1, |_| [28, 28, 28, 255]);
    top.blend = BlendMode::ColorBurn;
    top.fill_opacity = 0.5;
    d.layers.push(top);
    let got = render(&d, d.bounds()).px[0];
    let want = psblend::composite_fill(BlendMode::ColorBurn, rgba8([51, 51, 51, 255]), rgba8([28, 28, 28, 255]), 1.0, 0.5, 1.0);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");
}

fn overlay_chain(width: i32) -> Document {
    let mut d = rgb8_doc(width as u32, 1);
    let mut normal = raster_row("normal", width, |_| [28, 28, 28, 255]);
    normal.opacity = 222.0 / 255.0;
    let mut overlay = raster_row("overlay", width, |_| [255, 255, 255, 70]);
    overlay.blend = BlendMode::Overlay;
    d.layers.extend([raster_row("base", width, |_| [51, 51, 51, 255]), normal, overlay]);
    d
}

fn float_chain() -> [f32; 4] {
    let mid = psblend::composite_normal_rgb(rgba8([51, 51, 51, 255]), rgba8([28, 28, 28, 255]), 222.0 / 255.0);
    psblend::composite_gamma(BlendMode::Overlay, mid, rgba8([255, 255, 255, 70]), 1.0, 1.0)
}

fn check_tiles(d: &Document, cache: &PrefixCache) -> Buffer {
    let whole = render(d, d.bounds());
    assert_eq!(whole, render_tiled(d, d.bounds(), 7));
    for _ in 0..2 {
        let cached = render_cached(d, d.bounds(), cache);
        assert!(whole.px.iter().copied().map(bits).eq(cached.px.iter().copied().map(bits)));
    }
    let end = d.bounds().x1;
    let part = Rect::new(end - 3, 0, end, 1);
    assert_eq!(render_cached(d, part, cache).px, whole.px[end as usize - 3..]);
    whole
}

fn cached_solid_chain() -> Document {
    use photocraft_color::Color;
    use photocraft_doc::FillCache;

    let mut d = rgb8_doc(258, 1);
    let black = rgba8([0, 0, 0, 255]);
    let fill = Fill::Solid(Color::BLACK);
    let mut base = Layer::new("solid", LayerContent::Fill(fill.clone()));
    base.mask = Some(LayerMask::reveal_all());
    base.fill_cache = Some(FillCache { fill, surface: Surface::with_default(PixelFormat::RGBA8, &black) });
    let mut ink = raster_row("ink", 258, |_| [2, 2, 2, 255]);
    ink.mask = Some(mask_with(258, 1, |x, _| if x == 256 { 255 } else { 254 }));
    let mut soft = raster_row("soft", 258, |_| [35, 50, 50, 255]);
    soft.blend = BlendMode::SoftLight;
    let mut exclude = raster_row("exclude", 258, |_| [32, 37, 38, 29]);
    exclude.blend = BlendMode::Exclusion;
    d.layers.extend([base, ink, soft, exclude]);
    d
}

#[test]
fn cached_solid_clips_only_block_covered_replacements() {
    use photocraft_doc::vector::ShapeLayer;

    let cache = PrefixCache::default();
    let shape = |s| LayerContent::Shape(ShapeLayer { fill: Some(Fill::Solid(photocraft_color::Color::BLACK)), cache: Some(s), ..ShapeLayer::default() });
    let red = |b: &Buffer| [254, 255, 256, 257].map(|x| (b.px[x][0] * 255.0).round() as u8);
    for shape_base in [false, true] {
        for masked in [true, false] {
            let mut d = cached_solid_chain();
            let mut clip = Layer::new("clip", d.layers[0].content.clone());
            clip.clipped = true;
            clip.fill_cache = d.layers[0].fill_cache.clone();
            if shape_base {
                let cache = d.layers[0].fill_cache.take().unwrap();
                d.layers[0].content = shape(cache.surface);
            }
            let surface = &mut clip.fill_cache.as_mut().unwrap().surface;
            if masked {
                let mut m = LayerMask::hide_all();
                m.surface.write_pixel(254, 0, &[1.0]);
                clip.mask = Some(m);
            } else {
                *surface = Surface::new(PixelFormat::RGBA8);
                surface.write_pixel(254, 0, &[0.0, 0.0, 0.0, 1.0]);
            }
            let pixels = surface.clone();
            let hidden = check_tiles(&d, &cache);
            d.layers.insert(1, clip);
            let shown = check_tiles(&d, &cache);
            assert_eq!(shown.px[255], render(&d, Rect::new(255, 0, 256, 1)).px[0]);
            d.layers[1].visible = false;
            assert_eq!(check_tiles(&d, &cache), hidden);
            d.layers[1].visible = true;
            assert_eq!(check_tiles(&d, &cache), shown);
            d.layers[1].opacity = 0.0;
            assert_eq!(check_tiles(&d, &cache), hidden);
            d.layers[1].opacity = 0.5;
            assert_eq!(check_tiles(&d, &cache), shown);
            d.layers[1].opacity = 1.0;
            // Even the faintest real coverage still consumes the base.
            let mut faint = d.clone();
            if let Some(m) = &mut faint.layers[1].mask {
                m.surface.write_pixel(257, 0, &[1.0 / 255.0]);
            } else {
                faint.layers[1].fill_cache.as_mut().unwrap().surface.write_pixel(257, 0, &[0.0, 0.0, 0.0, 1.0 / 255.0]);
            }
            assert_eq!(red(&check_tiles(&faint, &cache)), [4, 5, 5, 4]);
            // Vary Fill alone with the clip still visible at full layer opacity.
            let fill_probe = |doc: &Document| {
                let mut probe = doc.clone();
                [0.0, 1.0 / 255.0].map(|fill| {
                    probe.layers[1].fill_opacity = fill;
                    red(&check_tiles(&probe, &cache))
                })
            };
            let solid_fill = fill_probe(&d);
            d.layers[1].fill_cache = None;
            d.layers[1].content = LayerContent::Raster(pixels.clone());
            let raster = check_tiles(&d, &cache);
            let raster_fill = fill_probe(&d);
            d.layers[1].content = shape(pixels);
            assert_eq!(check_tiles(&d, &cache), raster);
            assert_eq!(red(&hidden), [5; 4]);
            assert_eq!(red(&raster), [4, 5, 5, 5]);
            assert_eq!(shown, raster);
            assert_eq!([solid_fill, raster_fill, fill_probe(&d)], [[red(&hidden), red(&shown)]; 3]);
        }
    }
    assert!(cache.hits() > 0);
}

#[test]
fn empty_cached_windows_skip_feathered_base_and_clip_masks() {
    use photocraft_color::Color;
    use photocraft_doc::{FillCache, vector::ShapeLayer};
    use photocraft_rgb8::policy::{self, Inputs};
    use std::cell::Cell;

    let d = rgb8_doc(258, 1);
    let patterns = pattern::PreparedPatterns::new(&[], pattern::PREPARED_PATTERN_BYTES);
    let cx = Ctx::for_doc(&d, &patterns);
    let calls = Cell::new([0usize; 2]);
    let inputs = Inputs {
        canvas: d.bounds(),
        angle: d.global_light.angle,
        curve: adjust::contour_curve_lut,
        reach: &effects_reach,
        margin: effects::margin,
        source: advanced::effects_source,
        shapeless: advanced::shapeless,
        stroke: &|_| None,
        shape: &|_, _| panic!("no effects"),
        group_mask: &|_, _, _| panic!("no pass-through groups"),
        mask: &|l, r| {
            if masks::has_feather(l) {
                let mut count = calls.get();
                count[usize::from(l.clipped)] += 1;
                calls.set(count);
            }
            mask_vals(l, r, &cx)
        },
    };
    let cached = |shape, surface: Surface, clipped| {
        let fill = Fill::Solid(Color::WHITE);
        let mut l = Layer::new("cached", LayerContent::Fill(fill.clone()));
        if shape {
            l.content = LayerContent::Shape(ShapeLayer { fill: Some(fill), cache: Some(surface), ..ShapeLayer::default() });
        } else {
            l.fill_cache = Some(FillCache { fill, surface });
        }
        let mut m = LayerMask::reveal_all();
        m.feather = 2.0;
        m.surface.write_pixel(128, 0, &[0.0]);
        l.mask = Some(m);
        l.clipped = clipped;
        l
    };
    let under = raster_row("known", 258, |_| [0, 0, 0, 255]);
    let mut top = raster_row("probe", 258, |_| [255, 255, 255, 70]);
    top.blend = BlendMode::Overlay;
    let sample = |base, clip, x| {
        calls.set([0; 2]);
        let steps = policy::analyze(&[under.clone(), base, clip, top.clone()], Rect::new(x, 0, x + 1, 1), &inputs);
        (calls.get(), steps[2].permits(0))
    };
    let mut sparse = Surface::new(PixelFormat::RGBA8);
    sparse.write_pixel(256, 0, &[1.0; 4]);
    let opaque = Surface::with_default(PixelFormat::RGBA8, &[1.0; 4]);
    let faint = Surface::with_default(PixelFormat::RGBA8, &[1.0, 1.0, 1.0, 1.0 / 255.0]);
    for shape in [false, true] {
        let probe = |base, clip, x| sample(cached(shape, base, false), cached(false, clip, true), x);
        // The absent tile needs neither mask and leaves the known backdrop intact.
        assert_eq!(probe(sparse.clone(), opaque.clone(), 0), ([0, 0], true));
        let ([base, clip], permits) = probe(sparse.clone(), opaque.clone(), 256);
        assert!(base > 0 && clip > 0 && !permits);
        assert!(probe(sparse.clone(), opaque.clone(), 257).1, "transparent pixel inside the allocated tile");
        // Missing tiles can also be opaque or translucent. Only the clip is empty here.
        for (source, replaces) in [(opaque.clone(), true), (faint.clone(), false)] {
            let ([base, clip], permits) = probe(source, sparse.clone(), 0);
            assert!(base > 0);
            assert_eq!((clip, permits), (0, replaces));
        }
    }
}

#[test]
fn cached_solid_proves_only_opaque_byte_replacements() {
    use photocraft_color::Color;

    let mut d = cached_solid_chain();
    let black = rgba8([0, 0, 0, 255]);
    let cache = PrefixCache::default();
    let rounded = [5, 5, 5, 255];
    let float = [4, 5, 5, 255];
    assert_eq!(out_bytes(&check_tiles(&d, &cache))[255..257], [rounded; 2]);

    // The same black from an invalidated or high-precision cache carries no proof.
    for fmt in [PixelFormat::RGBA8, PixelFormat::RGBA16, PixelFormat::RGBA32F] {
        let mut other = d.clone();
        let c = other.layers[0].fill_cache.as_mut().unwrap();
        c.surface = Surface::with_default(fmt, &black);
        if fmt == PixelFormat::RGBA8 {
            c.fill = Fill::Solid(Color::WHITE);
        }
        assert_eq!(out_bytes(&check_tiles(&other, &cache))[255..257], [float, rounded]);
    }

    // Give holes and partial taps the same opaque black appearance without
    // a known byte origin. A clip can invalidate even a full replacement.
    let base = &mut d.layers[0];
    let surface = &mut base.fill_cache.as_mut().unwrap().surface;
    surface.write_pixel(250, 0, &[0.0; 4]);
    surface.write_pixel(251, 0, &[0.0, 0.0, 0.0, 0.5]);
    base.mask = Some(mask_with(258, 1, |x, _| match x {
        252 => 0,
        253 => 128,
        _ => 255,
    }));
    let mut clip = raster_row("clip", 258, |x| if x == 254 { [0, 0, 0, 255] } else { [0; 4] });
    clip.clipped = true;
    d.layers.insert(1, clip);
    d.layers.insert(0, Layer::new("float", LayerContent::Raster(Surface::with_default(PixelFormat::RGBA32F, &black))));
    let mixed = check_tiles(&d, &cache);
    assert_eq!(out_bytes(&mixed)[250..], [float, float, float, float, float, rounded, rounded, rounded]);
    assert_eq!(mixed.px[255], render(&d, Rect::new(255, 0, 256, 1)).px[0]);
    assert!(cache.hits() > 0);
}

#[test]
fn plain_shape_cache_replaces_the_byte_backdrop_only_under_opaque_ink() {
    use photocraft_color::Color;
    use photocraft_doc::vector::{Path, ShapeLayer, ShapeStroke, Subpath};
    use photocraft_doc::{Effect, FxCommon};

    let mut d = rgb8_doc(258, 1);
    let ink = rgba8([1, 1, 2, 255]);
    let color = Color::rgb(ink[0], ink[1], ink[2]);
    let mut under = Surface::with_default(PixelFormat::RGBA32F, &ink);
    under.write_pixel(255, 0, &[1.0; 4]);
    under.write_pixel(256, 0, &[0.0, 0.0, 0.0, 1.0]);
    let mut pixels = Surface::new(PixelFormat::RGBA8);
    let area = Rect::new(-1, 0, 258, 1);
    pixels.fill_rect(area, &ink);
    let shape = ShapeLayer {
        path: Path::new(vec![Subpath::polygon(&[(-1.0, 0.0), (258.0, 0.0), (258.0, 1.0), (-1.0, 1.0)])]),
        fill: Some(Fill::Solid(color)),
        cache: Some(pixels.clone()),
        ..ShapeLayer::default()
    };
    let mut top = Layer::raster("exclude", PixelFormat::RGBA8);
    top.surface_mut().unwrap().fill_rect(area, &rgba8([32, 37, 38, 4]));
    top.blend = BlendMode::Exclusion;
    d.layers.extend([Layer::new("under", LayerContent::Raster(under)), Layer::new("shape", LayerContent::Shape(shape.clone())), top]);
    let mut reference = d.clone();
    reference.layers[1].content = LayerContent::Raster(pixels.clone());
    let cache = PrefixCache::default();
    let expected = render(&reference, d.bounds());
    let actual = check_tiles(&d, &cache);
    assert_eq!(out_bytes(&actual)[255..257], out_bytes(&expected)[255..257]);
    assert_eq!(actual, expected);
    assert_eq!(actual, render_tiled(&d, d.bounds(), 258));
    assert_eq!(actual.px[256], render(&d, Rect::new(256, 0, 257, 1)).px[0]);

    // The same underlying float colour cannot prove a byte replacement.
    let red = |d: &Document| out_bytes(&check_tiles(d, &cache))[0][0];
    let mut absent = d.clone();
    let LayerContent::Shape(sh) = &mut absent.layers[1].content else { panic!("a shape") };
    sh.cache = None;
    let float = red(&absent);
    assert_ne!(float, red(&d));
    let overhang = render(&d, area);
    assert_eq!(out_bytes(&overhang)[0][0], float);
    assert_eq!(overhang.px[1..], actual.px);
    for format in [PixelFormat::RGBA16, PixelFormat::RGBA32F] {
        let mut other = d.clone();
        other.layers[1].content = LayerContent::Shape(ShapeLayer { cache: Some(Surface::with_default(format, &ink)), ..shape.clone() });
        assert_eq!(red(&other), float);
    }
    let mut styled = d.clone();
    styled.layers[1].effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Normal, 1.0), color });
    assert_eq!(red(&styled), float);
    let mut stroked = d.clone();
    stroked.layers[1].content = LayerContent::Shape(ShapeLayer { stroke: Some(ShapeStroke::default()), ..shape });
    assert_eq!(red(&stroked), float);
    for (opacity, fill) in [(0.5, 1.0), (1.0, 0.5)] {
        let mut faded = d.clone();
        faded.layers[1].opacity = opacity;
        faded.layers[1].fill_opacity = fill;
        assert_eq!(red(&faded), float);
    }

    let LayerContent::Shape(sh) = &mut d.layers[1].content else { panic!("a shape") };
    pixels.write_pixel(250, 0, &[0.0; 4]);
    pixels.write_pixel(251, 0, &[ink[0], ink[1], ink[2], 0.5]);
    sh.cache = Some(pixels);
    d.layers[1].mask = Some(mask_with(258, 1, |x, _| match x {
        252 => 0,
        253 => 254,
        _ => 255,
    }));
    let mut clip = Layer::raster("clip", PixelFormat::RGBA8);
    clip.clipped = true;
    clip.surface_mut().unwrap().write_pixel(254, 0, &ink);
    d.layers.insert(2, clip);
    let mixed = check_tiles(&d, &cache);
    assert!(out_bytes(&mixed)[250..255].iter().all(|p| p[0] == float));
    assert_eq!(mixed.px[255..], expected.px[255..]);
    assert!(cache.hits() > 0);
}

#[test]
fn feathered_shape_replaces_only_under_opaque_cached_ink() {
    use photocraft_color::Color;
    use photocraft_doc::vector::{Path, ShapeLayer, ShapeStroke, Subpath, VectorMask};
    use photocraft_doc::{Effect, FxCommon};

    let mut d = rgb8_doc(320, 48);
    let area = d.bounds();
    let ink = rgba8([1, 1, 2, 255]);
    let color = Color::rgb(ink[0], ink[1], ink[2]);
    let mut shape = ShapeLayer {
        path: Path::new(vec![Subpath::polygon(&[(236.0, 10.0), (276.0, 10.0), (276.0, 38.0), (236.0, 38.0)])]),
        fill: Some(Fill::Solid(color)),
        feather: 2.3,
        ..ShapeLayer::default()
    };
    let pixels = photocraft_vector::render_shape(&shape, PixelFormat::RGBA8, area);
    let mut samples = vec![[0; 4]; 320 * 48];
    pixels.read_rgba8_into(area, &mut samples);
    let counts = [0..=0, 1..=253, 254..=254, 255..=255].map(|a| samples.iter().filter(|p| a.contains(&p[3])).count());
    eprintln!("cached alpha 0/1..253/254/255: {counts:?}");
    assert!(counts.iter().all(|&n| n > 0));
    shape.cache = Some(pixels.clone());
    let mut top = Layer::raster("exclude", PixelFormat::RGBA8);
    top.surface_mut().unwrap().fill_rect(area, &rgba8([32, 37, 38, 4]));
    top.blend = BlendMode::Exclusion;
    d.layers.extend([Layer::new("under", LayerContent::Raster(Surface::with_default(PixelFormat::RGBA32F, &ink))), top]);
    let point = Rect::new(255, 24, 256, 25);
    let probe = |doc: &Document| out_bytes(&render(doc, point))[0];
    let float = probe(&d);
    d.layers.insert(1, Layer::new("cached", LayerContent::Raster(pixels)));
    let expected = render(&d, area);
    let byte = probe(&d);
    assert_ne!(byte, float);
    d.layers[1].content = LayerContent::Shape(shape.clone());
    let cache = PrefixCache::default();
    let whole = render(&d, area);
    eprintln!("opaque shape={:?}, raster={byte:?}, float={float:?}", probe(&d));
    assert_eq!(probe(&d), byte);
    assert!(whole == expected);
    assert!(whole == render_tiled(&d, area, 256));
    for _ in 0..2 {
        assert!(whole == render_cached(&d, area, &cache));
    }

    // Transparent samples preserve an earlier byte base, partial coverage consumes it.
    let mut known = d.clone();
    known.layers[0].content = LayerContent::Raster(Surface::with_default(PixelFormat::RGBA8, &ink));
    for (p, src) in out_bytes(&render(&known, area)).iter().zip(&samples) {
        assert_eq!(*p, if matches!(src[3], 0 | 255) { byte } else { float });
    }
    let mut clip = Layer::raster("clip", PixelFormat::RGBA8);
    clip.clipped = true;
    clip.surface_mut().unwrap().fill_rect(point, &ink);
    let mut clipped = d.clone();
    clipped.layers.insert(2, clip);
    assert_eq!(out_bytes(&render(&clipped, Rect::new(255, 24, 257, 25))), [float, byte]);

    // Keep the identical opaque cache while varying the guards independently.
    let mut guarded = d.clone();
    guarded.layers[1].mask = Some(LayerMask::reveal_all());
    assert_eq!(probe(&guarded), float);
    guarded.layers[1].mask = None;
    guarded.layers[1].vector_mask = Some(VectorMask::new(Path::default()));
    assert_eq!(probe(&guarded), float);
    guarded.layers[1].vector_mask = None;
    guarded.layers[1].effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Normal, 1.0), color });
    assert_eq!(probe(&guarded), float);
    for variant in [
        ShapeLayer { stroke: Some(ShapeStroke::default()), ..shape.clone() },
        ShapeLayer { density: 0.5, ..shape.clone() },
        ShapeLayer { fill: None, ..shape.clone() },
    ] {
        let mut guarded = d.clone();
        guarded.layers[1].content = LayerContent::Shape(variant);
        assert_eq!(probe(&guarded), float);
    }
    // The new base rule must not admit a soft shape as a zero-Fill direct clip.
    let mut soft_clip = Layer::new("soft clip", LayerContent::Shape(shape.clone()));
    soft_clip.clipped = true;
    soft_clip.fill_opacity = 0.0;
    clipped.layers[2] = soft_clip;
    assert_eq!(probe(&clipped), float);

    shape.path = shape.path.transform(&photocraft_geom::Affine::translate(20.0, 0.0));
    shape.cache = Some(photocraft_vector::render_shape(&shape, PixelFormat::RGBA8, area));
    d.layers[1].content = LayerContent::Shape(shape);
    let moved = render(&d, area);
    assert_eq!(probe(&d), float);
    assert!(moved == render_cached(&d, area, &cache));
    assert_eq!(render_cached(&d, point, &cache).px, render(&d, point).px);
    assert!(cache.hits() > 0);
}

#[test]
fn split_shape_clip_tracks_the_stroke_over_cached_replacements() {
    use photocraft_color::Color;
    use photocraft_doc::FillCache;
    use photocraft_doc::vector::{Path, ShapeLayer, ShapeStroke, StrokeAlign, Subpath};
    use photocraft_raster::Surface;

    let mut d = Document::new("split", Size::new(320, 48), ColorMode::Rgb, SampleType::U8);
    let area = d.bounds();
    let ink = [1.0 / 255.0, 1.0 / 255.0, 2.0 / 255.0, 1.0];
    let paint = Fill::Solid(Color::rgb(ink[0], ink[1], ink[2]));
    let mut base = ShapeLayer {
        path: Path::new(vec![Subpath::polygon(&[(236.0, 10.0), (276.0, 10.0), (276.0, 38.0), (236.0, 38.0)])]),
        feather: 2.3,
        fill: Some(paint.clone()),
        ..ShapeLayer::default()
    };
    base.cache = Some(photocraft_vector::render_shape(&base, PixelFormat::RGBA8, area));
    let mut pen = ShapeLayer {
        path: Path::new(vec![Subpath::polygon(&[(253.0, 14.0), (273.0, 14.0), (273.0, 34.0), (253.0, 34.0)])]),
        fill: Some(Fill::Solid(Color::WHITE)),
        stroke: Some(ShapeStroke { width: 4.0, align: StrokeAlign::Inside, ..ShapeStroke::default() }),
        ..ShapeLayer::default()
    };
    let mut clip = Layer::new("stroke", LayerContent::Shape(pen.clone()));
    clip.clipped = true;
    clip.fill_opacity = 0.0;
    clip.opacity = 0.25;
    let mut top = Layer::raster("exclude", PixelFormat::RGBA8);
    top.surface_mut().unwrap().fill_rect(area, &[32.0 / 255.0, 37.0 / 255.0, 38.0 / 255.0, 4.0 / 255.0]);
    top.blend = BlendMode::Exclusion;
    d.layers.extend([
        Layer::new("under", LayerContent::Raster(Surface::with_default(PixelFormat::RGBA32F, &ink))),
        Layer::new("base", LayerContent::Shape(base.clone())),
        clip,
        top,
    ]);
    let red = |px: &[[f32; 4]]| [246, 255, 256, 263].map(|x| (px[24 * 320 + x][0] * 255.0).round() as u8);
    let cache = PrefixCache::default();
    let mut plain = base.clone();
    plain.feather = 0.0;
    plain.cache = Some(photocraft_vector::render_shape(&plain, PixelFormat::RGBA8, area));
    let mut solid = Layer::new("solid", LayerContent::Fill(paint.clone()));
    solid.fill_cache = Some(FillCache { fill: paint, surface: Surface::with_default(PixelFormat::RGBA8, &ink) });
    let mut cached = pen.clone();
    cached.cache = Some(photocraft_vector::render_shape(&cached, PixelFormat::RGBA8, area));
    let outline = pen.clone();
    pen.stroke = None;
    // The faint stroke straddles a byte boundary if the scan restarts at x=256.
    let mut edge = d.clone();
    let point = Rect::new(256, 24, 257, 25);
    for cached in [true, false] {
        let mut faint = outline.clone();
        faint.path = Path::new(vec![Subpath::polygon(&[(251.5, 14.0), (260.98, 14.0), (260.98, 34.0), (251.5, 34.0)])]);
        faint.stroke.as_mut().unwrap().opacity = 0.0980392;
        if cached {
            faint.cache = Some(photocraft_vector::render_shape(&faint, PixelFormat::RGBA8, area));
        }
        edge.layers[2].content = LayerContent::Shape(faint.clone());
        let patterns = pattern::PreparedPatterns::new(&[], pattern::PREPARED_PATTERN_BYTES);
        let row = Rect::new(250, 24, 263, 25);
        let permissions = |r| {
            let _tail = crate::rgb8::TailGuard::set(crate::rgb8::ByteTail::Safe);
            let cx = Ctx::for_doc(&edge, &patterns);
            crate::rgb8::stack_tails(&edge.layers, r, &cx, None).last().unwrap().clone()
        };
        // Query before the first draw so even a cold prefix has to agree with the fitted stroke.
        let cold = permissions(row);
        let single = permissions(point);
        let (_, stroke) = crate::shape_split::split(&faint, area, d.depth).unwrap();
        let warm = permissions(row);
        assert!(stroke.pixel(256, 24)[3] > 0.0);
        assert!(!single.permits(0));
        for (i, x) in (row.x0..row.x1).enumerate() {
            let clear = stroke.pixel(x, 24)[3] == 0.0;
            assert_eq!((cold.permits(i), warm.permits(i)), (clear, clear), "cached={cached} x={x}");
        }
        for visible in [true, false, true] {
            edge.layers[2].visible = visible;
            let full = render(&edge, area);
            assert_eq!(full.px[24 * 320 + 256], render(&edge, point).px[0]);
            assert!(full == render_cached(&edge, area, &cache));
        }
    }
    let mut rows = Vec::new();
    for replacement in [d.layers[1].clone(), Layer::new("plain", LayerContent::Shape(plain)), solid] {
        d.layers[1] = replacement;
        for clip in [&outline, &cached, &pen] {
            d.layers[2].content = LayerContent::Shape(clip.clone());
            d.layers[2].visible = false;
            let off = render_cached(&d, area, &cache);
            d.layers[2].visible = true;
            let on = render(&d, area);
            assert!(on == render_tiled(&d, area, 320));
            for _ in 0..2 {
                assert!(on == render_cached(&d, area, &cache));
            }
            let damage = change_bounds(&d.layers[2], area).unwrap();
            assert!(!damage.contains(246, 24));
            assert!(off.px.iter().zip(&on.px).enumerate().all(|(i, (a, b))| a == b || damage.contains(i as i32 % 320, i as i32 / 320)));
            for x in [246, 255, 256, 263] {
                assert_eq!(render(&d, Rect::new(x, 24, x + 1, 25)).px[0], on.px[24 * 320 + x as usize]);
            }
            d.layers[2].mask = Some(LayerMask::hide_all());
            assert!(off == render_cached(&d, area, &cache));
            d.layers[2].mask = None;
            d.layers[2].visible = false;
            assert!(off == render_cached(&d, area, &cache));
            rows.push((red(&off.px), red(&on.px)));
        }
    }
    for r in rows.as_chunks::<3>().0 {
        assert_eq!(r[0], r[1]);
        assert_eq!(r[2].0, r[2].1);
        let (off, on) = r[0];
        assert_eq!([on[0], on[3]], [off[0], off[3]]);
        assert_ne!(off[1], on[1]);
        assert_eq!(on[1], on[2]);
    }
    assert!(cache.hits() > 0);
}

#[test]
fn a_float_consumer_cannot_restart_rounding_without_a_new_byte_base() {
    let mut d = overlay_chain(3);
    let plain = render(&d, d.bounds());
    // White Multiply happens to leave byte values, but results from the
    // float compositor carry no proof of how the colours were obtained.
    let mut float = raster_row("float", 3, |x| if x == 0 { [0; 4] } else { [255; 4] });
    float.blend = BlendMode::Multiply;
    d.layers.insert(1, float);
    d.layers.insert(2, raster_row("replace", 3, |x| if x == 2 { [51, 51, 51, 255] } else { [0; 4] }));
    let got = render(&d, d.bounds());
    assert_eq!(got.px, [plain.px[0], float_chain(), plain.px[2]]);
    assert_eq!(got, render_tiled(&d, d.bounds(), 1));
}

#[test]
fn distant_effect_preserves_tile_and_crop_equivalence() {
    use photocraft_doc::{Effect, FxCommon};
    let mut d = overlay_chain(260);
    let plain = render(&d, d.bounds());
    let mut top = raster_row("mark", 260, |x| if x == 259 { [255; 4] } else { [0; 4] });
    top.effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Normal, 1.0), color: photocraft_color::Color::BLACK });
    d.layers.push(top);
    let cache = PrefixCache::default();
    let whole = check_tiles(&d, &cache);
    assert_eq!(whole.px[256], render(&d, Rect::new(256, 0, 257, 1)).px[0]);
    assert_eq!(whole.px[256], plain.px[256]);
    assert_eq!(whole, render_tiled(&d, d.bounds(), 260));
    d.layers.last_mut().unwrap().visible = false;
    assert_eq!(plain, check_tiles(&d, &cache));

    // A lone group uses bounded tiles even across the origin. A noisy shadow
    // still takes its map from the whole shape on both sides of the tile edge.
    let mut mark = raster_row("shadow", 260, |x| if x == 254 || x == 258 { [255; 4] } else { [0; 4] });
    let mut shadow = Effect::default_drop_shadow();
    if let Effect::DropShadow(s) = &mut shadow {
        s.distance = 0.0;
        s.noise = 0.2;
    }
    mark.effects.items.push(shadow);
    d.layers.push(mark);
    let group = Layer::group("chain", d.layers.to_vec());
    let rect = Rect::new(-3, -2, 262, 3);
    assert_eq!(render_layer_in(&d, &group, rect), render_tiled(&d, rect, 300));
}

#[test]
fn nested_shadow_queries_are_bounded_by_source_tiles() {
    use photocraft_doc::Effect;
    use photocraft_rgb8::policy::{self, Inputs};
    use std::cell::Cell;
    let mut d = overlay_chain(512);
    let mut child = raster_row("ends", 512, |x| if x == 0 || x == 511 { [255; 4] } else { [0; 4] });
    let mut shadow = Effect::default_drop_shadow();
    if let Effect::DropShadow(s) = &mut shadow {
        s.size = 0.0;
        s.distance = 511.0;
        s.angle = 180.0;
        s.use_global_light = false;
    }
    let depth = 32;
    for _ in 0..depth {
        child = Layer::group("shadow", vec![child]);
        child.effects.items.push(shadow.clone());
    }
    d.layers.push(child);
    // Count only the support pass. Never allocate the actual effect maps.
    let calls = Cell::new(0usize);
    let margin = effects::margin(&d.layers[3]);
    let tiles = d.bounds().inflate(margin).tile_count() as usize;
    let inputs = Inputs {
        canvas: d.bounds(),
        angle: d.global_light.angle,
        curve: adjust::contour_curve_lut,
        reach: &|l| {
            calls.set(calls.get() + 1);
            assert!(calls.get() <= 4 * depth * tiles, "unbounded nested source reads");
            effects_reach(l)
        },
        margin: effects::margin,
        source: advanced::effects_source,
        shapeless: advanced::shapeless,
        stroke: &|_| None,
        shape: &|_, _| panic!("no vector or fill"),
        group_mask: &|_, _, _| panic!("no masked pass-through group"),
        mask: &|_, r| {
            assert!(r.width() <= RENDER_TILE as u32 && r.height() <= RENDER_TILE as u32);
            None
        },
    };
    let steps = policy::analyze(&d.layers, Rect::new(0, 0, 256, 1), &inputs);
    assert!(!steps[2].permits(0));
    assert!(steps[2].permits(1));
    assert!(calls.get() >= depth);

    // A narrow blur must grow by its physical radius per ancestor, never
    // by a whole neighbouring tile. Model a sparse periodic fill in place.
    let mut fill = Layer::new("periodic", LayerContent::Fill(photocraft_doc::Fill::Solid(photocraft_color::Color::WHITE)));
    fill.effects.items.push(Effect::ColorOverlay { common: photocraft_doc::FxCommon::new(BlendMode::Normal, 1.0), color: photocraft_color::Color::BLACK });
    if let Effect::DropShadow(s) = &mut shadow {
        s.size = 1.0;
        s.distance = 0.0;
    }
    let depth = 4;
    for _ in 0..depth {
        fill = Layer::group("blur", vec![fill]);
        fill.effects.items.push(shadow.clone());
    }
    let center = Rect::new(768, 768, 1024, 1024);
    let support = center.inflate(depth * effects::margin(&fill));
    let pixels = Cell::new(0);
    let inputs = Inputs {
        canvas: center.inflate(768),
        reach: &effects_reach,
        shape: &|_, r| {
            pixels.set(pixels.get() + r.width() * r.height());
            assert!(pixels.get() <= support.width() * support.height(), "excess fill samples: {}", pixels.get());
            (r.y0..r.y1).flat_map(|y| (r.x0..r.x1).map(move |x| f32::from(x % 256 == 128 && y % 256 == 128))).collect()
        },
        ..inputs
    };
    d.layers[3] = fill;
    policy::analyze(&d.layers, center, &inputs);
    assert!(pixels.get() > 0);
}

#[test]
fn an_off_canvas_group_source_has_the_same_support_in_a_crop() {
    use photocraft_doc::{Effect, FxCommon};
    let mut d = overlay_chain(2);
    let mut mark = Layer::raster("outside", PixelFormat::RGBA8);
    mark.surface_mut().unwrap().write_pixel(-3, 0, &[1.0; 4]);
    mark.effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Normal, 1.0), color: photocraft_color::Color::WHITE });
    let mut group = Layer::group("shadow", vec![mark]);
    let mut shadow = Effect::default_drop_shadow();
    if let Effect::DropShadow(s) = &mut shadow {
        s.size = 0.0;
        s.use_global_light = false;
        s.angle = 180.0;
        s.distance = 1.0;
    }
    group.effects.items.push(shadow);
    d.layers.push(group);
    assert_eq!(render(&d, d.bounds()).px[1], render(&d, Rect::new(1, 0, 2, 1)).px[0]);
}

#[test]
fn exterior_coverage_beyond_source_neighborhood_keeps_float_backdrop() {
    use photocraft_doc::{Contour, Effect, FxCommon, adjust::CurvePoint};
    let mut pairs = Vec::new();
    for (end, x, distance) in [(519, 300, 0.0), (1536, 600, 600.0)] {
        let mut d = overlay_chain(end + 1);
        let mut mark = Layer::raster("sparse", PixelFormat::RGBA8);
        for i in [0, end] {
            mark.surface_mut().unwrap().write_pixel(i, 0, &[1.0; 4]);
        }
        let mut shadow = Effect::default_drop_shadow();
        if let Effect::DropShadow(s) = &mut shadow {
            s.common = FxCommon::new(BlendMode::Normal, 0.36);
            s.distance = distance;
            s.angle = 180.0;
            s.use_global_light = false;
            s.size = 0.0;
            if distance == 0.0 {
                let points = [(0.0, 1.0), (0.5, 0.0), (1.0, 1.0)].into_iter().map(|(input, output)| CurvePoint { input, output }).collect();
                s.contour = Contour::Custom { name: String::new(), points, corners: vec![true; 3] };
            }
        }
        mark.effects.items.push(Effect::ColorOverlay { common: FxCommon::new(BlendMode::Dissolve, 1.0), color: photocraft_color::Color::WHITE });
        mark.effects.items.push(shadow);
        d.layers.push(mark);
        let got = render(&d, d.bounds()).px[x];
        let rect = Rect::new(x as i32, 0, x as i32 + 1, 1);
        assert_eq!(got, render(&d, rect).px[0]);
        // The same continuous blend with rounding explicitly unavailable.
        d.layers[2].advanced.blend_interior = true;
        let float = render(&d, rect).px[0];
        assert!(float[0] < float_chain()[0]);
        pairs.push((got, float));
    }
    assert!(pairs.iter().all(|(a, b)| a == b), "{pairs:?}");
}

#[test]
fn isolated_multiply_reads_float_even_with_only_byte_children() {
    let mut d = overlay_chain(8);
    let plain = render(&d, d.bounds());
    let mut wrapped = Layer::group("chain", d.layers.to_vec());
    assert_eq!(render_layer(&wrapped, d.bounds()).px[0], float_chain());
    assert_eq!(render_layer_in(&d, &wrapped, d.bounds()), plain);
    wrapped.blend = BlendMode::Normal;
    assert_eq!(render_layer_in(&d, &wrapped, d.bounds()).px[0], float_chain());
    let mut group = Layer::group("isolated", vec![raster_row("white", 8, |i| if i == 0 { [255; 4] } else { [0; 4] })]);
    group.blend = BlendMode::Multiply;
    d.layers.push(group);
    let whole = render(&d, d.bounds());
    assert_eq!(whole, render_tiled(&d, d.bounds(), 1));
    assert_eq!(whole.px[0], float_chain());
    assert_eq!(whole.px[1..], plain.px[1..]);
    d.layers.last_mut().unwrap().children_mut().unwrap().clear();
    assert_eq!(render(&d, d.bounds()), plain);
    let rgb = PixelFormat::new(ColorMode::Rgb, SampleType::U8, false);
    for (fmt, rgba) in [(rgb, [1.0; 4]), (PixelFormat::RGBA16, [1.0, 1.0, 1.0, 1.0 / 32768.0])] {
        let mut surface = Surface::with_default(fmt, &rgba[..fmt.channels()]);
        let mut top = Layer::new("sparse", LayerContent::Raster(surface.clone()));
        top.blend = BlendMode::Multiply;
        d.layers[3] = top;
        let sparse = render(&d, d.bounds());
        let want = psblend::composite_gamma(BlendMode::Multiply, float_chain(), surface.rgba(0, 0), 1.0, 1.0);
        assert_eq!(sparse.px[0], want);
        surface.write_pixel(10, 0, &[0.0; 4][..fmt.channels()]);
        d.layers[3].content = LayerContent::Raster(surface);
        assert_eq!(render(&d, d.bounds()), sparse);
    }
}

#[test]
fn masked_pass_through_visibility_redraws_only_child_support() {
    let cases = [(false, None), (false, Some([0; 4])), (false, Some([255, 255, 255, 128])), (true, Some([0; 4])), (true, Some([255; 4]))];
    for (fractional, pixel) in cases {
        let mut d = overlay_chain(260);
        let mut child = Layer::raster("sparse", PixelFormat::RGBA8);
        if let Some(p) = pixel {
            child.surface_mut().unwrap().write_pixel(259, 0, &rgba8(p));
        }
        child.visible = false;
        let id = child.id;
        let (mut children, mask) = if fractional {
            child.blend = BlendMode::Multiply;
            (d.layers.split_off(1), mask_with(260, 1, |_, _| 126))
        } else {
            (Vec::new(), LayerMask::reveal_all())
        };
        children.push(child);
        let mut group = Layer::group("masked", children);
        group.mask = Some(mask);
        d.layers.push(group);
        let cache = PrefixCache::default();
        let mut displayed = check_tiles(&d, &cache);
        for visible in [true, false] {
            let before = layer_change_bounds(&d, id).unwrap();
            d.layer_mut(id).unwrap().visible = visible;
            let damage = before.union(&layer_change_bounds(&d, id).unwrap());
            assert!(!damage.contains(0, 0));
            if !damage.is_empty() {
                let local = render_cached(&d, damage, &cache);
                displayed.px[damage.x0 as usize..damage.x1 as usize].copy_from_slice(&local.px);
            }
            let full = check_tiles(&d, &cache);
            assert_eq!(full, render_tiled(&d, d.bounds(), 260));
            for (x, (&local, &cold)) in displayed.px.iter().zip(&full.px).enumerate() {
                assert_eq!(bits(local), bits(cold), "x={x}, visible={visible}, fractional={fractional}, pixel={pixel:?}, damage={damage:?}");
            }
            if let Some(p) = pixel.filter(|p| visible && p[3] != 0) {
                if fractional {
                    let k = 126.0 / 255.0;
                    assert_eq!(full.px[259][0], 51.0 / 255.0 * (1.0 - k) + float_chain()[0] * k);
                } else {
                    assert_eq!(full.px[259], psblend::composite_normal_rgb(float_chain(), rgba8(p), 1.0));
                }
            }
        }
    }
}

#[test]
fn partial_source_fallback_preserves_float_predecessors() {
    for (mode, clipped) in [(BlendMode::Overlay, false), (BlendMode::Normal, false), (BlendMode::Normal, true)] {
        let mut d = overlay_chain(4);
        let plain = render(&d, d.bounds());
        let mut top = raster_row("partial", 4, |x| if x == 0 { [255, 255, 255, 128] } else { [0; 4] });
        top.blend = mode;
        top.clipped = clipped;
        let mut src = rgba8([255, 255, 255, 128]);
        if mode == BlendMode::Overlay {
            top.mask = Some(mask_with(4, 1, |_, _| 128));
            src[3] *= 128.0 / 255.0;
        }
        d.layers.push(top);
        let full = check_tiles(&d, &PrefixCache::default());
        assert_eq!(full.px[1..], plain.px[1..]);
        let expected = if clipped {
            // White atop white preserves the base's colour and alpha, but needs its float blend.
            float_chain()
        } else if mode == BlendMode::Normal {
            psblend::composite_normal_rgb(float_chain(), src, 1.0)
        } else {
            psblend::composite_gamma(mode, float_chain(), src, 1.0, 1.0)
        };
        assert_eq!(bits(full.px[0]), bits(expected), "{mode:?}, clipped={clipped}");
    }
}

#[test]
fn clipped_rectangle_samples_match_the_document_tile_before_quantization() {
    use crate::rgb8::{ByteTail, TailGuard, group_mask, stack_tails};
    use photocraft_doc::{Path, Subpath, VectorMask};

    let mut d = rgb8_doc(5, 2);
    let mut child = raster_row("ink", 5, |_| [234, 234, 234, 255]);
    child.opacity = 234.0 / 255.0;
    let mut group = Layer::group("window", vec![child]);
    let rect = |l, r| Subpath::polygon(&[(l, 0.0), (r, 0.0), (r, 2.0), (l, 2.0)]);
    group.vector_mask = Some(VectorMask::new(Path::new(vec![rect(0.0, 1.4), rect(3.0 + 105.0 / 255.0, 5.0)])));
    let mut clip = Layer::raster("hidden", d.pixel_format());
    clip.visible = false;
    clip.clipped = true;
    d.layers = vec![raster_row("base", 5, |_| [0, 0, 0, 255]), group, clip].into();
    let patterns = pattern::PreparedPatterns::new(&[], pattern::PREPARED_PATTERN_BYTES);
    let cx = Ctx::for_doc(&d, &patterns);
    let row = Rect::new(0, 0, 5, 1);
    let original = mask_vals(&d.layers[1], row, &cx).unwrap();
    let exact: f32 = 150.0 / 255.0;
    assert_eq!(original[3].to_bits() + 1, exact.to_bits());
    let _guard = TailGuard::set(ByteTail::Safe);
    let mut checks = Vec::new();
    for left in 0..=3 {
        let r = Rect::new(left, 0, 5, 1);
        let values = group_mask(&d.layers[1], r, true, &cx).values.unwrap();
        let steps = stack_tails(&d.layers, r, &cx, None);
        let ByteTail::Group(children) = &steps[1] else { panic!("missing group") };
        let permitted = children[0].permits((3 - left) as usize);
        eprintln!("left={left} mask={:08x?} child={permitted}", values.iter().map(|v| v.to_bits()).collect::<Vec<_>>());
        checks.push((left, values, permitted));
    }
    for (left, values, permitted) in checks {
        assert_eq!(values, original[left as usize..]);
        assert!(!permitted);
    }

    // White over an isolated black group makes its masked alpha observable.
    d.layers[1].children_mut().unwrap()[0] = raster_row("black", 5, |_| [0, 0, 0, 255]);
    d.layers[2].visible = true;
    d.layers[2].surface_mut().unwrap().fill_rect(row, &[1.0; 4]);
    let point = Rect::new(3, 0, 4, 1);
    assert_eq!(render(&d, row).get(3, 0)[0], original[3]);
    assert_eq!(render(&d, point).get(3, 0)[0], original[3]);
}

#[test]
fn pass_through_mask_releases_only_zero_coverage() {
    let mut d = overlay_chain(260);
    let plain = render(&d, d.bounds());
    let mut burn = raster_row("burn", 260, |_| [224, 224, 224, 255]);
    burn.blend = BlendMode::ColorBurn;
    let mut group = Layer::group("masked", vec![burn]);
    group.mask = Some(mask_with(260, 1, |x, _| [0, 1, 128, 255][x % 4]));
    d.layers.push(group);
    let cache = PrefixCache::default();
    let float = float_chain();
    let burned = psblend::composite_gamma(BlendMode::ColorBurn, float, rgba8([224, 224, 224, 255]), 1.0, 1.0);
    for feather in [0.0, 1.0] {
        d.layers[3].mask.as_mut().unwrap().feather = feather;
        let patterns = pattern::PreparedPatterns::new(&[], pattern::PREPARED_PATTERN_BYTES);
        let coverage = mask_vals(&d.layers[3], d.bounds(), &Ctx::for_doc(&d, &patterns)).unwrap();
        let result = check_tiles(&d, &cache);
        for (i, k) in coverage.into_iter().enumerate() {
            let expected = if k == 0.0 { plain.px[i][0] } else { float[0] * (1.0 - k) + burned[0] * k };
            assert_eq!(result.px[i][0], expected, "pixel {i}, mask {k}");
        }
    }
    // A zero mask on an integer adjustment still leaves its final rounding step.
    let mut adjustment = Layer::new("adjustment", LayerContent::Adjustment(Adjustment::Invert));
    adjustment.mask = Some(LayerMask::hide_all());
    d.layers[3] = adjustment;
    assert_eq!(check_tiles(&d, &cache).px[0][0], (float[0] * 255.0).round() / 255.0);
}

fn filtered_normal(width: i32) -> Layer {
    use photocraft_doc::{SmartFilter, SmartObject, SmartSource};
    let pixels = raster_row("cache", width, |_| [28, 28, 28, 255]);
    let mut smart = SmartObject::new(SmartSource::Linked { path: "source".into() }, photocraft_geom::Affine::IDENTITY, pixels.surface().cloned());
    smart.smart_filters.push(SmartFilter {
        command: "adjust.curves".into(),
        params: Default::default(),
        blend: BlendMode::Normal,
        opacity: 1.0,
        visible: true,
    });
    let mut layer = Layer::new("filtered", LayerContent::Smart(smart));
    layer.opacity = 222.0 / 255.0;
    layer
}

#[test]
fn filtered_cache_checks_white_at_each_pixel_before_user_coverage() {
    let mut d = overlay_chain(5);
    let user = mask_with(5, 1, |x, _| if x == 3 { 157 } else { 255 });
    d.layers[1].mask = Some(user.clone());
    let plain = render(&d, d.bounds());
    let mut layer = filtered_normal(5);
    layer.mask = Some(user);
    if let LayerContent::Smart(smart) = &mut layer.content {
        smart.filter_mask = Some(mask_with(6, 1, |x, _| [255, 254, 128, 255, 255, 0][x]));
    }
    d.layers[1] = layer;
    let got = check_tiles(&d, &PrefixCache::default());
    assert_eq!(got, render_tiled(&d, d.bounds(), 1));
    assert_eq!(got.px[0], plain.px[0]);
    assert_eq!(got.px[1..3], [float_chain(); 2]);
    assert_eq!(got.px[3..], plain.px[3..]);
    let mut clipped = d.clone();
    let mut clip = Layer::raster("clip", PixelFormat::RGBA8);
    clip.clipped = true;
    clip.blend = BlendMode::Multiply;
    clip.opacity = 0.5;
    clip.surface_mut().unwrap().write_pixel(4, 0, &[0.0, 0.0, 0.0, 1.0]);
    clipped.layers.insert(2, clip);
    let result = check_tiles(&clipped, &PrefixCache::default());
    assert_eq!(result.px[..4], got.px[..4]);
    assert_ne!(result.px[4], got.px[4]);
    if let LayerContent::Smart(smart) = &mut d.layers[1].content {
        smart.interpolation = Some(photocraft_geom::Interpolation::Nearest);
    }
    assert_eq!(render(&d, d.bounds()).px[0], float_chain());
}

#[test]
fn smart_children_keep_fractional_and_outer_dependencies() {
    let mut d = overlay_chain(4);
    let byte = render(&d, d.bounds()).px[0][0];
    let overlay = d.layers.pop().unwrap();
    let mut inner = Layer::group("mixed", vec![filtered_normal(4), overlay]);
    inner.mask = Some(mask_with(4, 1, |x, _| if x == 0 { 128 } else { 255 }));
    d.layers[1] = inner;
    let mut white = raster_row("white", 4, |_| [255; 4]);
    white.blend = BlendMode::Multiply;
    let mut later = Layer::group("masked successor", vec![white]);
    later.mask = Some(mask_with(4, 1, |x, _| u8::from(x == 3)));
    let mut last = Layer::group("partial", vec![raster_row("spot", 4, |x| if x == 2 { [255; 4] } else { [0; 4] })]);
    last.opacity = 51.0 / 255.0;
    d.layers.extend([later, last]);
    let float = float_chain()[0];
    let mix = |b: f32, s: f32, k: f32| b * (1.0 - k) + s * k;
    let before = [mix(51.0 / 255.0, float, 128.0 / 255.0), byte, float, mix(float, float, 1.0 / 255.0)];
    let got = check_tiles(&d, &PrefixCache::default());
    for (x, b) in before.into_iter().enumerate() {
        assert_eq!(got.px[x][0], mix(b, if x == 2 { 1.0 } else { b }, 51.0 / 255.0), "pixel {x}");
    }
    assert_eq!(got, render_tiled(&d, d.bounds(), 1));
}

#[test]
fn cached_smart_prefix_tracks_both_directions_of_a_suffix_edit() {
    let mut d = rgb8_doc(4, 1);
    let grey = photocraft_color::Color::rgb(0.2, 0.2, 0.2);
    d.layers.push(Layer::new("base", LayerContent::Fill(Fill::Solid(grey))));
    d.layers.push(Layer::group("prefix", vec![filtered_normal(4)]));
    let mut group = Layer::group("suffix", vec![raster_row("white", 4, |_| [255; 4])]);
    group.blend = BlendMode::Multiply;
    d.layers.push(group);
    let cache = PrefixCache::default();
    let shown = check_tiles(&d, &cache);
    d.layers[2].visible = false;
    assert_ne!(shown, check_tiles(&d, &cache));
    d.layers[2].visible = true;
    assert_eq!(shown, check_tiles(&d, &cache));
    assert!(cache.hits() > 0);
}

/// A following adjustment layer (nonlinear successor) disables the byte path below it: the chain
/// stays float until the adjustment's own 8-bit quantisation.
#[test]
fn adjustment_successor_disables_byte_path() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [51, 51, 51, 255]));
    let mut mid = raster_row("mid", 1, |_| [28, 28, 28, 255]);
    mid.opacity = 222.0 / 255.0;
    d.layers.push(mid);
    let mut ov = raster_row("ov", 1, |_| [255, 255, 255, 70]);
    ov.blend = BlendMode::Overlay;
    d.layers.push(ov);
    // Identity Levels at 100 %: null, but any adjustment after the layers is a nonlinear successor.
    d.layers.push(Layer::new("levels", LayerContent::Adjustment(Adjustment::identity_levels())));
    assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [39, 39, 39, 255]);
}

/// A following Color Burn layer (unsupported mode) disables the byte path below it: the float
/// chain is kept, bit for bit.
#[test]
fn color_burn_successor_disables_byte_path() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [51, 51, 51, 255]));
    let mut mid = raster_row("mid", 1, |_| [28, 28, 28, 255]);
    mid.opacity = 222.0 / 255.0;
    d.layers.push(mid);
    let mut ov = raster_row("ov", 1, |_| [255, 255, 255, 70]);
    ov.blend = BlendMode::Overlay;
    d.layers.push(ov);
    let mut cb = raster_row("burn", 1, |_| [128, 128, 128, 255]);
    cb.blend = BlendMode::ColorBurn;
    d.layers.push(cb);
    let got = render(&d, d.bounds()).px[0];
    let f = psblend::composite_normal_rgb(rgba8([51, 51, 51, 255]), rgba8([28, 28, 28, 255]), 222.0 / 255.0);
    let g = psblend::composite_gamma(BlendMode::Overlay, f, rgba8([255, 255, 255, 70]), 1.0, 1.0);
    let want = psblend::composite_gamma(BlendMode::ColorBurn, g, rgba8([128, 128, 128, 255]), 1.0, 1.0);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");
}

/// A clipped pass-through group (the compositor clones the base as an opaque buffer for its
/// children) must not let its children take the byte path.
#[test]
fn clipped_pass_through_group_children_keep_float_path() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("base", 1, |_| [51, 51, 51, 255]));
    let mut c1 = Layer::raster("c1", PixelFormat::RGBA8);
    c1.surface_mut().unwrap().write_pixel(0, 0, &rgba8([28, 28, 28, 255]));
    c1.opacity = 222.0 / 255.0;
    let mut c2 = Layer::raster("c2", PixelFormat::RGBA8);
    c2.surface_mut().unwrap().write_pixel(0, 0, &rgba8([255, 255, 255, 70]));
    c2.blend = BlendMode::Overlay;
    let adj = Layer::new("levels", LayerContent::Adjustment(Adjustment::identity_levels()));
    let mut group = Layer::group("clipped group", vec![c1, c2, adj]);
    group.clipped = true;
    d.layers.push(group);
    // Children composited in float: 51 → 30.976 → 39.48, then the adjustment quantises to 39.
    // (A byte path in the cloned opaque base would give 40.)
    assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [39, 39, 39, 255]);
}

/// A pass-through group's own fractional mask mixes the children's byte result with the backdrop
/// (existing group logic); a later normal layer over that non-byte mix falls back to float.
#[test]
fn group_feather_mask_mixes_children_result_with_backdrop() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [51, 51, 51, 255]));
    let mut c1 = Layer::raster("c1", PixelFormat::RGBA8);
    c1.surface_mut().unwrap().write_pixel(0, 0, &rgba8([28, 28, 28, 255]));
    c1.opacity = 222.0 / 255.0;
    let mut c2 = Layer::raster("c2", PixelFormat::RGBA8);
    c2.surface_mut().unwrap().write_pixel(0, 0, &rgba8([255, 255, 255, 70]));
    c2.blend = BlendMode::Overlay;
    let mut group = Layer::group("feathered", vec![c1, c2]);
    group.mask = Some(mask_with(1, 1, |_, _| 128));
    d.layers.push(group);
    let got = render(&d, d.bounds()).px[0];
    let k = 128.0f32 / 255.0;
    let before = 51.0f32 / 255.0;
    let child = 40.0f32 / 255.0;
    let expect = before * (1.0 - k) + child * k;
    assert!((got[0] - expect).abs() < 2e-6, "{got:?} vs {expect}");
    // The float path would have mixed the unrounded 39.48, a visibly different value.
    let float_mix = before * (1.0 - k) + (39.4798f32 / 255.0) * k;
    assert!((got[0] - float_mix).abs() > 5e-4, "{got:?} vs float {float_mix}");
}

/// A zero group mask restores the backdrop exactly, leaving the byte result of the children hidden.
#[test]
fn zero_group_mask_restores_backdrop_exactly() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [51, 51, 51, 255]));
    let mut c1 = Layer::raster("c1", PixelFormat::RGBA8);
    c1.surface_mut().unwrap().write_pixel(0, 0, &rgba8([28, 28, 28, 255]));
    c1.opacity = 222.0 / 255.0;
    let mut c2 = Layer::raster("c2", PixelFormat::RGBA8);
    c2.surface_mut().unwrap().write_pixel(0, 0, &rgba8([255, 255, 255, 70]));
    c2.blend = BlendMode::Overlay;
    let mut group = Layer::group("hidden", vec![c1, c2]);
    group.mask = Some(LayerMask::hide_all());
    d.layers.push(group);
    assert_eq!(bits(render(&d, d.bounds()).px[0]), bits(rgba8([51, 51, 51, 255])));
}

/// The row fast path and the buffer path produce identical bits for a qualifying layer.
#[test]
fn row_fast_path_and_buffer_path_agree() {
    let rect = Rect::new(0, 0, 19, 1);
    for (mode, alpha, opacity, mask) in [
        (BlendMode::Normal, 255u8, 222.0 / 255.0, Some(128u8)),
        (BlendMode::SoftLight, 255, 1.0, Some(64)),
        (BlendMode::Overlay, 70, 1.0, None),
        (BlendMode::Exclusion, 200, 1.0, None),
    ] {
        let mut d = rgb8_doc(19, 1);
        d.layers.push(raster_row("bg", 19, |x| {
            let v = [0u8, 3, 51, 127, 128, 200, 255][x % 7];
            [v, v.wrapping_add(17), 255 - v, 255]
        }));
        let mut l = raster_row("top", 19, |x| {
            let v = [255u8, 0, 127, 128, 129, 77, 200][x % 7];
            [v, v.wrapping_add(31), v / 2, alpha]
        });
        l.blend = mode;
        l.opacity = opacity;
        if let Some(m) = mask {
            l.mask = Some(mask_with(19, 1, |x, _| if x % 4 == 0 { 255 } else { m }));
        }
        let patterns = pattern::PreparedPatterns::new(&[], pattern::PREPARED_PATTERN_BYTES);
        let cx = Ctx::for_doc(&d, &patterns);
        let mut backdrop = Buffer::filled(rect, [51.0 / 255.0, 80.0 / 255.0, 200.0 / 255.0, 1.0]);
        let _tail = crate::rgb8::TailGuard::set(crate::rgb8::ByteTail::Safe);
        let mut row_path = backdrop.clone();
        crate::composite::composite_pixel_layer(&l, l.surface().unwrap(), &mut row_path, &cx);
        let content = crate::content::render_content(&l, rect, &cx).unwrap();
        let mut buffer_path = backdrop.clone();
        assert!(blend_layer_rgb8(&mut buffer_path, &content, &l, &[], &cx, &crate::InfallibleBufferAlloc), "{mode:?} handled");
        for c in 0..4 {
            for i in 0..19 {
                assert_eq!(row_path.px[i][c].to_bits(), buffer_path.px[i][c].to_bits(), "{mode:?} px {i}");
            }
        }
        backdrop.px[0] = buffer_path.px[0];
    }
}

/// Narrowing: a Normal layer at full opacity, without a user mask, whose coverage is only a
/// partially transparent source pixel keeps the float path (bit-identical); a lower-opacity
/// variant still takes the byte rule.
#[test]
fn normal_partial_alpha_at_full_opacity_keeps_float_path() {
    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [255, 255, 255, 255]));
    d.layers.push(raster_row("top", 1, |_| [51, 26, 153, 128]));
    let got = render(&d, d.bounds()).px[0];
    let want = psblend::composite_normal_rgb(rgba8([255, 255, 255, 255]), rgba8([51, 26, 153, 128]), 1.0);
    assert_eq!(bits(got), bits(want), "{got:?} vs {want:?}");

    let mut d = rgb8_doc(1, 1);
    d.layers.push(raster_row("bg", 1, |_| [255, 255, 255, 255]));
    let mut top = raster_row("top", 1, |_| [51, 26, 153, 128]);
    top.opacity = 163.0 / 255.0;
    d.layers.push(top);
    assert_eq!(out_bytes(&render(&d, d.bounds()))[0], [189, 181, 222, 255]);
}

/// Zero coverage (alpha 0 or a zero mask) leaves the backdrop's bytes untouched.
#[test]
fn zero_coverage_leaves_backdrop_bytes() {
    let mut d = rgb8_doc(5, 1);
    d.layers.push(raster_row("bg", 5, |x| {
        let v = [0u8, 255, 51, 128, 200][x];
        [v, v, v, 255]
    }));
    let mut z = raster_row("zero", 5, |_| [255, 0, 255, 0]);
    z.blend = BlendMode::Overlay;
    d.layers.push(z);
    let mut zm = raster_row("zeromask", 5, |_| [255, 0, 255, 255]);
    zm.blend = BlendMode::Exclusion;
    zm.mask = Some(LayerMask::hide_all());
    d.layers.push(zm);
    let got = out_bytes(&render(&d, d.bounds()));
    let bg_bytes: Vec<[u8; 4]> = (0..5)
        .map(|x| {
            let v = [0u8, 255, 51, 128, 200][x];
            [v, v, v, 255]
        })
        .collect();
    assert_eq!(got, bg_bytes);
}
