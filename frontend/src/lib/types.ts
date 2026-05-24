/**
 * Shared API types.
 *
 * Most market/position/funding payloads use snake_case for compatibility with
 * the Python API, while a few Node-only endpoints still return camelCase
 * payloads (notably collateral and some local risk/orderbook shapes).
 */

export type OptionType = 'call' | 'put';
export type Side = 'long' | 'short';

export interface Greeks {
  delta: number;
  gamma: number;
  theta: number;
  vega: number;
}

export interface OptionQuote {
  strike: number;
  option_type: OptionType;
  bid: number;
  ask: number;
  mid: number;
  iv: number;
  bid_iv: number | null;
  ask_iv: number | null;
  bid_size: number;
  ask_size: number;
  greeks: Greeks;
  residual_risk_premium_bid?: number;
  residual_risk_premium_ask?: number;
  residual_gamma_premium_bid?: number;
  residual_gamma_premium_ask?: number;
  residual_vega_premium_bid?: number;
  residual_vega_premium_ask?: number;
  margin_required: number;
  funding_rate_hourly: number;
  taker_fee_rate?: number;
  open_interest?: number | null;
  volume_24h?: number | null;
}

export interface Trade {
  id: string;
  asset: string;
  strike: number;
  option_type: OptionType;
  is_long: boolean;
  size: number;
  entry_mark: number;
  entry_spot: number;
  realized_pnl: number;
  status: string;
  opened_at: number | null;
  closed_at: number | null;
}

export type OrderStatus =
  | 'created'
  | 'open'
  | 'partially_filled'
  | 'filled'
  | 'cancelled'
  | 'expired'
  | 'rejected';

export type OrderType = 'market' | 'limit' | 'stop' | 'stop_limit';
export type OrderDuration = 'GTC' | 'IOC' | 'FOK' | 'Day';

export interface OrderFill {
  id: string;
  order_id: string;
  position_id: string | null;
  fill_size: number;
  fill_price: number;
  hedge_cost: number;
  created_at: number;
}

export interface OptionsOrder {
  id: string;
  user: string;
  asset: string;
  strike: number;
  option_type: OptionType;
  is_long: boolean;
  size: number;
  filled_size: number;
  remaining_size: number;
  limit_price: number | null;
  stop_price: number | null;
  order_type: OrderType;
  duration: OrderDuration;
  status: OrderStatus;
  margin_reserved: number;
  expires_at: number | null;
  triggered_at: number | null;
  created_at: number;
  updated_at: number;
  last_error: string | null;
  rejection_reason: string | null;
  fills: OrderFill[];
}

export interface Position {
  id: string;
  user: string;
  asset: string;
  strike: number;
  option_type: OptionType;
  is_long: boolean;
  size: number;
  entry_mark: number;
  current_mark: number;
  current_spot: number;
  margin_locked: number;
  accumulated_funding: number;
  delta: number;
  gamma: number;
  theta: number;
  vega: number;
  unrealized_pnl: number;
  net_pnl: number;
  status: string;
  opened_at: number;
}

export interface PositionFundingHistoryEvent {
  mark_twap: number;
  payoff: number;
  rate: number;
  payment: number;
  settled_at: string;
}

export interface PositionDetail extends Position {
  entry_spot: number;
  realized_pnl: number;
  funding_history: PositionFundingHistoryEvent[];
}

export interface PortfolioGreeks {
  net_delta: number;
  net_gamma: number;
  net_theta: number;
  net_vega: number;
  position_count: number;
}

export interface HedgeStatus {
  symbol: string;
  target_delta: number;
  net_gamma?: number;
  current_hedge: number;
  deficit: number;
  is_balanced: boolean;
  threshold?: number;
  gamma_shock_delta?: number;
}

export interface FundingRate {
  strike: number;
  option_type: OptionType;
  hourly_rate: number;
  daily_rate: number;
  annualized_pct?: number;
}

export interface StrategyLeg {
  strike: number;
  option_type: OptionType;
  side: Side;
  size: number;
}

export interface StrategyAnalysis {
  net_greeks: Greeks;
  max_loss: number | null;
  max_profit: number | null;
  breakevens: number[];
  margin_required: number;
  payoff_curve: { spot: number; pnl: number }[];
  legs: StrategyLeg[];
}

export interface CollateralBalance {
  user: string;
  exists: boolean;
  // Collateral endpoints currently come from the Node backend in camelCase.
  cashBalance: number;
  equity: number;
  marginLocked: number;
  withdrawable: number;
  marginState?: string;
}

export interface FundingProjection {
  position_id: string;
  projected_payment: number;
  direction: 'pay' | 'receive';
  accumulated_total: number;
  next_settlement_in: number;
}

export interface FundingRatesResponse {
  asset: string;
  spot: number | null;
  next_settlement_in: number;
  rates: FundingRate[];
}

export interface FundingHistoryEvent {
  mark_twap: number;
  spot: number;
  payoff: number;
  rate: number;
  payment: number;
  settled_at: string;
}

export interface FundingHistory {
  position_id: string;
  total_paid: number;
  event_count: number;
  events: FundingHistoryEvent[];
}

export interface RiskSummary {
  // snake_case (Python backend)
  total_positions?: number;
  total_margin_locked?: number;
  is_halted?: boolean;
  // camelCase (legacy clients)
  totalPositions?: number;
  totalMarginLocked?: number;
  isHalted?: boolean;
  [key: string]: unknown;
}

export interface OrderbookLevel {
  price: number;
  size: number;
}

export interface OrderbookData {
  symbol: string;
  mid: number | null;
  bids: [number, number][];
  asks: [number, number][];
}

export interface WSBalance {
  cashBalance: number;
  equity: number;
  marginLocked: number;
  withdrawable: number;
  marginState: string;
}

export interface WSUpdate {
  type: string;
  timestamp: number;
  spot: Record<string, number>;
  portfolio_greeks: PortfolioGreeks;
  // Python WS currently emits asset-keyed map; legacy emits a single hedge object.
  hedge: HedgeStatus | Record<string, HedgeStatus> | null;
  funding_countdown: number;
  positions: Position[];
  orders: OptionsOrder[];
  balance: WSBalance | null;
  is_halted: boolean;
  halt_reasons: string[];
}

/**
 * Event-driven push delivered the moment the logged-in user's state changes
 * (position opened/closed/filled, order created/filled/cancelled, cash mutated).
 * Carries only the user-scoped slice; spot/hedge/funding/halt fields come from
 * the most recent `WSUpdate` snapshot. Merge by overlaying these fields onto
 * the latest snapshot.
 */
export interface WSRealtimeUpdate {
  type: 'realtime_update';
  event: string;
  user: string;
  timestamp: number;
  positions: Position[];
  orders: OptionsOrder[];
  portfolio_greeks: PortfolioGreeks;
  balance: WSBalance | null;
  meta: Record<string, unknown>;
}

/** Reserved for future global events (halt, settlement). */
export interface WSRealtimeGlobal {
  type: 'realtime_global';
  event: string;
  timestamp: number;
  data: Record<string, unknown>;
}
