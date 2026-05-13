use criterion::{black_box, criterion_group, criterion_main, Criterion};
use perennia_math::{
    compute_position_margin_native,
    compute_position_margin_batch_native,
    compute_spread_margin_native,
    liquidation_price_native,
    PositionMarginInput,
};
use perennia_math::types::{Leg, OptionType, Side};

fn bench_position_margin_short(c: &mut Criterion) {
    c.bench_function("compute_position_margin short 45 scenarios", |b| {
        b.iter(|| compute_position_margin_native(
            black_box(50000.0), black_box(50000.0), black_box(0.6),
            black_box(1.0), black_box(OptionType::Call), black_box(false),
            black_box(0.0), black_box(1.0 / 8760.0), black_box(0.75),
        ))
    });
}

fn bench_position_margin_batch_100(c: &mut Criterion) {
    #[allow(clippy::cast_precision_loss)]
    let inputs: Vec<PositionMarginInput> = (0..100).map(|i| PositionMarginInput {
        s: 50000.0,
        k: 40000.0 + (i as f64) * 200.0,
        sigma: 0.6,
        size: 1.0,
        option_type: if i % 2 == 0 { OptionType::Call } else { OptionType::Put },
        is_long: false,
        r: 0.0,
        f: 1.0 / 8760.0,
        maintenance_pct: 0.75,
    }).collect();
    c.bench_function("compute_position_margin_batch x100", |b| {
        b.iter(|| compute_position_margin_batch_native(black_box(&inputs)))
    });
}

fn bench_spread_margin_4leg(c: &mut Criterion) {
    let legs = vec![
        Leg { strike: 45000.0, option_type: OptionType::Put, side: Side::Long, size: 1.0 },
        Leg { strike: 50000.0, option_type: OptionType::Put, side: Side::Short, size: 1.0 },
        Leg { strike: 55000.0, option_type: OptionType::Call, side: Side::Short, size: 1.0 },
        Leg { strike: 60000.0, option_type: OptionType::Call, side: Side::Long, size: 1.0 },
    ];
    c.bench_function("compute_spread_margin 4-leg condor", |b| {
        b.iter(|| compute_spread_margin_native(
            black_box(50000.0), black_box(0.6), black_box(&legs),
            black_box(0.0), black_box(1.0 / 8760.0), black_box(0.75),
        ))
    });
}

fn bench_liquidation_short_call(c: &mut Criterion) {
    c.bench_function("liquidation_price short call", |b| {
        b.iter(|| liquidation_price_native(
            black_box(50000.0), black_box(50000.0), black_box(0.6),
            black_box(1.0), black_box(OptionType::Call), black_box(false),
            black_box(5000.0), black_box(0.75), black_box(0.0), black_box(1.0 / 8760.0),
        ))
    });
}

criterion_group!(benches, bench_position_margin_short, bench_position_margin_batch_100, bench_spread_margin_4leg, bench_liquidation_short_call);
criterion_main!(benches);
