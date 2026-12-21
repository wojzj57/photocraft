//! Private rendering helpers for CPU, GPU, editing and preview.
//! Consumers keep their existing public interfaces.
#![forbid(unsafe_code)]
#![deny(clippy::unwrap_used, clippy::expect_used, clippy::panic, clippy::unimplemented, clippy::todo, clippy::unreachable)]

pub mod masks;
pub mod policy;
pub mod rectangles;
