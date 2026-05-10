use criterion::{black_box, criterion_group, criterion_main, Criterion};
use perennia_math::everlasting_price_and_greeks_native;
use perennia_math::types::OptionType;

fn bench_everlasting_price_and_greeks(c: &mut Criterion) {
    c.bench_function("everlasting_price_and_greeks atm 50 terms", |b| {
        b.iter(|| everlasting_price_and_greeks_native(
            black_box(50000.0), black_box(50000.0), black_box(0.6),
            black_box(0.0), black_box(1.0 / 8760.0),
            black_box(OptionType::Call), black_box(50),
        ))
    });
}

criterion_group!(benches, bench_everlasting_price_and_greeks);
criterion_main!(benches);
