use criterion::{black_box, criterion_group, criterion_main, Criterion};
use perennia_math::prelude::*;

fn bench_bs_price(c: &mut Criterion) {
    c.bench_function("bs_price atm 1h", |b| {
        b.iter(|| bs_price(
            black_box(50000.0), black_box(50000.0), black_box(1.0 / 8760.0),
            black_box(0.6), black_box(0.0), black_box(OptionType::Call),
        ))
    });
}

fn bench_bs_greeks(c: &mut Criterion) {
    c.bench_function("bs_greeks atm 1h", |b| {
        b.iter(|| bs_greeks(
            black_box(50000.0), black_box(50000.0), black_box(1.0 / 8760.0),
            black_box(0.6), black_box(0.0), black_box(OptionType::Call),
        ))
    });
}

criterion_group!(benches, bench_bs_price, bench_bs_greeks);
criterion_main!(benches);
