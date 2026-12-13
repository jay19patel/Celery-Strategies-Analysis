// Shapes returned by the FastAPI backend (backend/app/api/routes). Kept in one place so a renamed
// field is one edit and one type error, not a blank cell somewhere on a page.

export type Broker = "paper" | "delta";
export type Side = "buy" | "sell";
export type OptionKind = "call" | "put";

/** A strategy's measured record in R (`trading/edge.py`). */
export interface StrategyRecord {
  trades_r: number;
  expectancy_r: number | null;
  ci_low_r: number | null;
  ci_high_r: number | null;
  kelly: number | null;
  verdict: "unproven" | "positive" | "negative" | "unclear";
}

/** A Pydantic model's JSON schema, as far as a form needs it. */
export interface ParamSchema {
  properties: Record<string, { type?: string; title?: string; description?: string; default?: unknown; minimum?: number; maximum?: number }>;
}

export interface StrategyConfig {
  enabled: boolean;
  paper: boolean;
  live: boolean;
  underlyings: string[];
  params: Record<string, unknown>;
}

/** One strategy as GET /strategies describes it: one file in backend/app/strategies. */
export interface StrategyInfo {
  name: string;
  family: "perp" | "options";
  version: number;
  label: string;
  summary: string;
  // options
  view?: "neutral" | "bullish" | "bearish" | "volatile" | "directional";
  premium?: "credit" | "debit";
  risk?: "defined" | "undefined";
  required_checks?: string[];
  // perpetual
  stop_rule?: string;
  target_rule?: string;
  interval?: string;
  lookback?: number;
  max_hold_hours?: number;
  config: StrategyConfig;
  params: Record<string, number | boolean | string>;
  schema: ParamSchema;
  /** the enabled underlyings it runs on, both switches applied */
  underlyings_on: string[];
  /** the brokers its automatic entries go to */
  brokers: Broker[];
  record: StrategyRecord;
  /** the multiple of the configured risk its entries get on paper, and why it is not 1 */
  sizing: { scale: number; why: string };
  /** average fill against the price it decided on, in R; > 0 better than planned */
  slippage_r: number | null;
  latest: { strategy?: string; symbol?: string; bar_time?: number; at?: number; reason: string; decision?: DirectionalDecision | null }[];
}

export interface StrategiesResponse {
  strategies: StrategyInfo[];
  underlyings: string[];
  brokers: BrokerStatus[];
  jobs: { perp: JobStatus | null; options: JobStatus | null };
  /** the regime score an option strategy needs before it is built */
  min_score: number;
}

export interface PerpStats {
  open_24h: number | null;
  high_24h: number | null;
  low_24h: number | null;
  change_24h_pct: number | null;
  volume_24h: number | null;
  turnover_24h_usd: number | null;
  oi_usd: number | null;
  funding_rate_pct: number | null;
  bid: number | null;
  ask: number | null;
}

export interface ExpirySummary {
  expiry: number;
  label: string;
  hours: number;
  contracts: number;
  atm_strike: number | null;
  atm_iv: number | null;
  skew_25d: number | null;
  call_oi: number;
  put_oi: number;
  pcr_oi: number | null;
  pcr_volume: number | null;
  max_pain: number | null;
  call_wall: number | null;
  put_wall: number | null;
  straddle: number | null;
  implied_move: number | null;
  implied_move_pct: number | null;
}

export interface Overview {
  underlying: string;
  spot: number | null;
  perpetual: string;
  mark: number | null;
  stats: PerpStats | null;
  expiries: ExpirySummary[];
  default_expiry: number;
  realised_vol: { "24h": number | null; "7d": number | null; reference: number | null };
}

export interface ChainSide {
  symbol: string;
  mark: number | null;
  bid: number | null;
  ask: number | null;
  iv: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
  oi: number;
  volume: number;
}

export interface ChainRow {
  strike: number;
  call?: ChainSide;
  put?: ChainSide;
}

export interface Chain {
  underlying: string;
  expiry: number;
  spot: number;
  summary: ExpirySummary;
  rows: ChainRow[];
}

export interface StrategyScore {
  score: number;
  reasons: string[];
}

export interface RegimeMetrics {
  spot: number;
  atm_iv: number | null;
  rv_24h: number | null;
  rv_7d: number | null;
  vol_premium: number | null;
  rv_ratio: number | null;
  change_24h_pct: number | null;
  z_24h: number | null;
  rsi_1h: number | null;
  range_position_24h: number | null;
  implied_move_pct: number | null;
  max_pain: number | null;
  max_pain_distance_pct: number | null;
  pcr_oi: number | null;
  skew_25d: number | null;
  call_wall: number | null;
  put_wall: number | null;
  bars: number;
}

export interface Regime {
  underlying: string;
  expiry: number;
  label: string;
  direction: number;
  direction_parts: string[];
  metrics: RegimeMetrics;
  scores: Record<string, StrategyScore>;
  notes: string[];
  hours_to_expiry?: number;
}

export interface PlanLeg {
  symbol: string;
  kind: OptionKind;
  strike: number;
  side: Side;
  ratio: number;
  price: number;
  mark: number | null;
  bid: number | null;
  ask: number | null;
  iv: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
  contract_value: number;
  spread_pct: number | null;
}

export interface Plan {
  strategy: string;
  underlying: string;
  expiry: number;
  spot: number;
  legs: PlanLeg[];
}

export interface Analysis {
  net_premium: number;
  kind: "credit" | "debit";
  max_profit: number | null;
  max_loss: number | null;
  breakevens: number[];
  pop: number | null;
  expected_value: number | null;
  pop_realised: number | null;
  expected_value_realised: number | null;
  reward_risk: number | null;
  margin: number;
  greeks: { delta: number | null; gamma: number | null; theta: number | null; vega: number | null };
  expected_move: number;
  curve?: { price: number; pnl: number }[];
  entry_fees: number;
  round_trip_fees: number;
}

export interface Check {
  name: string;
  ok: boolean;
  detail: string;
  required: boolean;
}

export interface Sizing {
  broker: Broker;
  unit_risk: number;
  equity?: number;
  available?: number;
  suggested_qty?: number;
  worst_case_pct?: number | null;
  margin_ok?: boolean;
  error?: string;
}

export interface Preview {
  strategy: string;
  label: string;
  plan: Plan;
  qty: number;
  hours_to_expiry: number;
  iv: number | null;
  analysis: Analysis;
  checks: Check[];
  ok: boolean;
  sizing: Sizing[];
}

export interface Leg {
  id: number;
  structure_id: string;
  idx: number;
  symbol: string;
  kind: OptionKind | "perp";
  strike: number;
  side: Side;
  size: number;
  contract_value: number;
  entry_price: number | null;
  exit_price: number | null;
  entry_fee: number;
  exit_fee: number;
  mark: number | null;
  bid: number | null;
  ask: number | null;
}

export type StructureStatus = "opening" | "open" | "closing" | "closed" | "failed" | "error";

export interface OrderRecord {
  client_order_id: string;
  structure_id: string;
  broker: Broker;
  purpose: "open" | "close" | "unwind" | "settle" | "stop";
  symbol: string;
  side: Side;
  size: number;
  limit_price: number;
  status: "pending" | "filled" | "failed" | "unknown";
  fill_price: number | null;
  filled_size: number;
  fee: number;
  exchange_id: string;
  error: string;
  created_at: number;
  updated_at: number;
}

export interface Structure {
  id: string;
  broker: Broker;
  underlying: string;
  strategy: string;
  /** the strategy's `version` when it opened */
  strategy_version?: number | null;
  label: string;
  source: "auto" | "manual";
  status: StructureStatus;
  /** options structures exit on P&L; a perp position at its strategy's stop and target prices */
  instrument: "options" | "perp";
  kind: "credit" | "debit" | "long" | "short";
  stop_price: number | null;
  target_price: number | null;
  reason: string;
  expiry: number;
  expiry_label: string;
  hours_left: number;
  qty: number;
  entry_spot: number | null;
  exit_spot: number | null;
  entry_cash: number;
  exit_cash: number;
  fees: number;
  pnl: number | null;
  max_profit: number | null;
  max_loss: number | null;
  margin: number;
  take_profit_pct: number;
  stop_loss_pct: number;
  take_profit_usd: number | null;
  stop_loss_usd: number | null;
  held_to_settlement: boolean; // a capped credit: no stop, take profit or time exit
  // A perpetual's exits as % from entry (positive is profit), and its trailing stop.
  stop_pct?: number | null;
  target_pct?: number | null;
  initial_stop_pct?: number | null;
  trail?: {
    active: boolean;
    initial_stop: number | null;
    moved: number;
    moved_r: number | null;
    best: number | null;
    best_pct: number | null;
    locked_in_pct: number | null;
    rule: string;
  };
  exit_prices?: { target: number; stop: number }; // one option: its premium at the take profit and the stop
  mark_pnl: number | null;
  opened_at: number;
  closed_at: number | null;
  close_reason: string;
  error: string;
  decision_id: number | null;
  legs: Leg[];
  live: {
    pnl: number | null;
    pnl_mid: number | null;
    missing: string[];
    spot: number | null;
    /** fees already charged on this structure's legs */
    fees_paid?: number;
    /** fees closing the held legs now would charge; null without a quote on every leg */
    exit_fees?: number | null;
  } | null;
  orders?: OrderRecord[];
  /** of the legs still held, in the underlying's units; null when a held option has no fresh quote */
  greeks?: { delta: number; gamma: number; theta: number; vega: number } | null;
}

export interface AppNotification {
  id: number;
  ts: number;
  type: string;
  level: "info" | "warning" | "error";
  message: string;
  data: Record<string, unknown> | null;
  read_at: number | null;
}

export interface NotificationPage {
  rows: AppNotification[];
  total: number;
  unread: number;
  page: number;
  pages: number;
  size: number;
}

export interface OrderPage {
  rows: OrderRecord[];
  total: number;
  page: number;
  pages: number;
  size: number;
}

export interface Account {
  broker: Broker;
  currency: string;
  equity: number;
  available: number;
  margin_used: number;
  cash: number;
  extra: Record<string, unknown>;
}

export interface BrokerStatus {
  name: Broker;
  active: boolean;
  ready: boolean;
  not_ready: string;
  auto: boolean;
  halted: string;
  real_money: boolean;
  env: string;
  /** why its positions do not match the exchange, which blocks its entries */
  reconcile?: string;
}

/** Every entry stopped (Stop all, or the drawdown limit), until resumed. */
export interface StopState {
  reason: string;
  at: number;
}

export interface Accounts {
  accounts: Partial<Record<Broker, Account | { error: string }>>;
  brokers: BrokerStatus[];
  /** each broker's trading day: the equity the daily loss limit measures from, and any halt */
  today: Partial<Record<Broker, { day: string; start_equity: number | null; halted: string }>>;
  stopped: StopState | null;
}

export interface Summary {
  trades: number;
  wins: number;
  losses: number;
  win_rate: number | null;
  pnl: number;
  gross_pnl?: number;
  fees: number;
  avg_win: number | null;
  avg_loss: number | null;
  profit_factor: number | null;
  expectancy: number | null;
  best: number | null;
  worst: number | null;
  avg_hold_hours: number | null;
  max_drawdown?: number;
  sharpe?: number | null;
  sortino?: number | null;
  /** P&L over what each trade risked at entry (`trading/edge.py`), with its 95% bootstrap range */
  trades_r?: number;
  expectancy_r?: number | null;
  ci_low_r?: number | null;
  ci_high_r?: number | null;
  verdict?: EdgeVerdict;
}

/** positive / negative: the whole 95% range on one side of zero; unclear: it spans zero; unproven: under 30 trades */
export type EdgeVerdict = "unproven" | "positive" | "negative" | "unclear";

/** a broker's equity at the start of a trading day */
/** from what the rules said to what paid, in [since, until) */
export interface Stats {
  overall: Summary & { max_drawdown: number; sharpe?: number | null; sortino?: number | null };
  /** auto trades by the regime score they were opened on ("60-69"), plus "manual" */
  curve: { ts: number; pnl: number; trade: number; strategy: string; id: string }[];
  daily: Record<string, number>;
}

export interface Candidate {
  strategy: string;
  label: string;
  score: number;
  reasons: string[];
  status?: string;
  analysis?: Omit<Analysis, "curve">;
  legs?: { symbol: string; side: Side; kind: OptionKind; strike: number; price: number }[];
  checks?: Check[];
  ok?: boolean;
}

export interface Decision {
  id: number;
  ts: number;
  underlying: string;
  action: "open" | "skip" | "error";
  strategy: string;
  reason: string;
  expiry: number | null;
  spot: number | null;
  /** plus what the auto-trader recorded about this cycle: the score a strategy had to beat */
  regime: (Omit<Regime, "underlying" | "expiry"> & { min_score?: number; hours_to_expiry?: number }) | null;
  candidates: Candidate[] | null;
  orders: Record<string, { structure_id?: string; status?: string; qty?: number; error?: string; refused?: string }> | null;
}

export interface JobStatus {
  id: string;
  label: string;
  schedule: string;
  runs: number;
  failures: number;
  last_run: number | null;
  last_ms: number | null;
  last_error: string;
  last_result: string;
  next_run: number | null;
}

export interface AutoStatus {
  brokers: BrokerStatus[];
  job: JobStatus | null;
  config: {
    interval_minutes: number;
    min_score: number;
    underlyings: string[];
    strategies: string[];
    risk_per_trade_pct: number;
    max_spread_pct: number;
    exit_before_expiry_minutes: number;
  };
  now: Decision[]; // the latest decision per underlying, skips included: live, not stored
}

export interface EventRow {
  id: number;
  ts: number;
  type: string;
  level: "info" | "warning" | "error";
  message: string;
  data: Record<string, unknown> | null;
}

export interface LiveEvent {
  type: string;
  message: string;
  level: "info" | "warning" | "error";
  data: Record<string, unknown>;
  ts: number;
}

export interface SystemStatus {
  started_at: number;
  stopped: StopState | null;
  uptime_seconds: number;
  feed: {
    ws_url: string;
    rest_url: string;
    websocket: { connected: boolean; since: number | null; last_message: number | null; reconnects: number; messages: number; error: string };
    rest: { last_refresh: number | null; error: string };
    prices: Record<string, { price: number; index: number | null; age_seconds: number; fresh: boolean }>;
    options: Record<string, number>;
    rest_calls: Record<string, { count: number; errors: number; last_ms: number; last_error: string }>;
  };
  jobs: JobStatus[];
  brokers: BrokerStatus[];
  notifications: { enabled: string[]; channels: Record<string, { sent: number; failed: number; last_at: number | null; last_error: string }> };
  events: { counts: Record<string, number>; dashboards: number };
  delta_api: Record<string, { count: number; errors: number; last_ms: number; last_error: string }>;
}

export type SettingsValues = Record<string, unknown> & {
  paper_active: boolean;
  delta_active: boolean;
  delta_env: "demo" | "live";
  is_real_money: boolean;
  active_brokers: Broker[];
  underlyings: string[];
  day_timezone: string;
};

export interface SettingsResponse {
  values: SettingsValues;
  limits: Record<string, { minimum?: number; maximum?: number }>;
  live_confirm_phrase: string;
}

export interface LivePrice {
  spot: number | null;
  mark: number | null;
  change_24h_pct: number | null;
  high_24h: number | null;
  low_24h: number | null;
  funding_rate_pct: number | null;
  oi_usd: number | null;
  bid: number | null;
  ask: number | null;
  atm_iv: number | null;
  pcr_oi: number | null;
  max_pain: number | null;
}

export interface DirectionalDecision {
  side: Side | null;
  reason: string;
  entry: number | null;
  stop: number | null;
  target: number | null;
  rr: number | null;
}

export interface SignalRow {
  id: number;
  ts: number;
  strategy: string;
  symbol: string;
  interval: string;
  bar_time: number;
  side: Side | "";
  action: "open" | "skip" | "error";
  reason: string;
  entry: number | null;
  stop: number | null;
  target: number | null;
  rr: number | null;
  orders: Record<string, { structure_id?: string; status?: string; qty?: number; error?: string; refused?: string }> | null;
}

// -- fibonacci ------------------------------------------------------------------------------

/** GET /lab — every strategy signal traded on its own (`backend/app/trading/lab.py`). */
export interface LabStrategy {
  strategy: string;
  family: "perp" | "options";
  trades: number;
  open: number;
  wins: number;
  win_rate: number | null;
  avg_r: number | null;
  total_r: number;
  /** its own paper account: the starting balance, what it is worth now, the profit and its % */
  start: number;
  equity: number;
  pnl: number;
  return_pct: number;
  profit_factor: number | null;
  /** the deepest fall from the account's peak, % */
  max_drawdown_pct: number;
  best_r: number | null;
  worst_r: number | null;
  taken: number;
  taken_r: number;
  skipped: number;
  skipped_r: number;
  verdict: EdgeVerdict;
  ci_low_r: number | null;
  ci_high_r: number | null;
  /** [closed_at, the account's equity] as each trade closed */
  curve: [number, number][];
}

export interface LabPair {
  a: string;
  b: string;
  /** how many times the two held the same coin at once */
  overlaps: number;
  same: number;
  opposite: number;
  /** each side's trades in those overlaps, counted once, and the money they made */
  a_trades: number;
  b_trades: number;
  a_wins: number;
  b_wins: number;
  a_pnl: number;
  b_pnl: number;
}

/** One lab trade, with everything its own detail shows (`GET /lab/{strategy}`). */
export interface LabTrade {
  id: string;
  strategy: string;
  family: "perp" | "options";
  underlying: string;
  symbol: string;
  direction: number;
  status: "open" | "closed";
  opened_at: number;
  closed_at: number | null;
  /** why the strategy gave the signal */
  reason: string;
  /** what the real account did with the same signal, when it did not take it */
  note: string;
  exit_reason: string;
  taken: boolean;
  qty: number;
  entry: number | null;
  exit_price: number | null;
  stop: number | null;
  initial_stop: number | null;
  target: number | null;
  r: number | null;
  pnl: number | null;
  pnl_pct: number | null;
  /** what 1R was in money on the size the account took */
  risk_cash: number;
  margin: number;
  expiry: number | null;
  legs: { symbol: string; kind: string; strike: number; side: "buy" | "sell"; size: number; price: number; contract_value: number }[] | null;
  worst_case: number | null;
  fees: number;
  settle: boolean;
  /** the strategy's account right after this trade closed */
  equity_after?: number;
}

export interface LabDetail {
  strategy: string;
  days: number;
  start: number;
  record: LabStrategy | null;
  /** what the account sizes it at (`edge.scale` on its lab record) */
  sizing: { scale: number; why: string };
  trades: LabTrade[];
}

export interface LabResponse {
  days: number;
  strategies: LabStrategy[];
  pairs: LabPair[];
  totals: { trades: number; open: number; taken: number; overlaps: number; opposite: number };
}
