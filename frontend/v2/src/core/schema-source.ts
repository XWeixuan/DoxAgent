import type * as W from "@contract";
import type { NwdCase, NwdConfig, NwdStatus } from "./nwd";
export type WireNwdStatus = W.Response<NwdStatus>;
export type WireNwdConfig = W.Response<NwdConfig>;
export type WireNwdCase = W.Response<W.Resource<NwdCase>>;
export type WireSourceCatalog = W.Response<W.Resource<W.SourceCatalog>>;
export type WireOperationsOverview = W.Response<W.Resource<W.AgentOperationsPage>>;
export type WireRevenueSnapshot = W.Response<W.RevenueSnapshot>;
export type WireRevenueEvaluation = W.Response<W.RevenueEvaluation>;
export type WireRevenueReport = W.Response<W.Resource<W.RevenueReport>>;
export type WireRevenueDetail = W.Response<W.Resource<W.RevenueDetail>>;
export type WireMessageStream = W.StreamEnvelope<W.MessageDelta>;
export type WireGraphStream = W.StreamEnvelope<W.GraphDelta>;
export type WireAuthConfig = W.Response<W.AuthConfig>;
export type WirePrincipal = W.Response<W.Principal>;
export type WireCapabilities = W.Response<W.Capabilities>;
export type WireReadContext = W.Response<W.ReadContext>;
export type WireStatus = W.Response<W.Resource<W.OverviewStatus>>;
export type WireOpenRouterBalance = W.Response<W.Resource<W.OpenRouterBalance>>;
export type WireMetrics = W.Response<W.Resource<W.OverviewMetrics>>;
export type WireTickers = W.Response<W.Resource<W.Page<W.TickerOverview>>>;
export type WireNavigation = W.Response<W.Resource<W.Page<W.TickerNavigation>>>;
export type WireTicker = W.Response<W.Resource<W.TickerState>>;
export type WireInitialization = W.Response<
  W.Resource<W.InitializationProgress>
>;
export type WireOperation = W.Response<W.Operation>;
export type WireContent = W.Response<W.Resource<W.ContentChunk>>;
export type WireCitations = W.Response<W.Resource<W.Page<W.Citation>>>;
export type WireResearch = W.Response<W.Resource<W.ResearchSummary>>;
export type WireRuns = W.Response<W.Resource<W.Page<W.RunSummary>>>;
export type WireFutureNodes = W.Response<W.Resource<W.Page<W.FutureNodeRow>>>;
export type WireExpectations = W.Response<W.Resource<W.ExpectationsSummary>>;
export type WireShells = W.Response<W.Resource<W.Page<W.ShellSummary>>>;
export type WireShellContent = W.Response<W.Resource<W.ShellContent>>;
export type WireUnit = W.Response<W.Resource<W.ExpectationUnit>>;
export type WirePolicyContext = W.Response<W.Resource<W.PolicyContext>>;
export type WirePolicyShells = W.Response<
  W.Resource<W.Page<W.PolicyShellSummary>>
>;
export type WirePolicyMetrics = W.Response<W.Resource<W.PolicyMetrics>>;
export type WirePolicies = W.Response<W.Resource<W.Page<W.PolicySummary>>>;
export type WirePolicy = W.Response<W.Resource<W.PolicyDetail>>;
export type WireChanges = W.Response<W.Resource<W.Page<W.ChangeEvent>>>;
export type WireLibrary = W.Response<W.Resource<W.LibraryRef>>;
export type WireEventMetrics = W.Response<W.Resource<W.EventMetrics>>;
export type WireEvents = W.Response<W.Resource<W.Page<W.EventSummary>>>;
export type WireEvent = W.Response<W.Resource<W.EventDetail>>;
export type WireFacts = W.Response<W.Resource<W.Page<W.FactRow>>>;
export type WireDeltaDays = W.Response<W.Resource<W.Page<W.DeltaDay>>>;
export type WireDelta = W.Response<W.Resource<W.ReferenceDelta>>;
export type WireBusStatus = W.Response<W.Resource<W.BusStatus>>;
export type WireBusMetrics = W.Response<W.Resource<W.BusMetrics>>;
export type WireBusDashboard = W.Response<W.Resource<W.BusDashboard>>;
export type WireSources = W.Response<W.Resource<W.Page<W.SourceStatus>>>;
export type WireMessages = W.Response<W.Resource<W.MessageBaseline>>;
export type WireMessage = W.Response<W.Resource<W.MessageSummary>>;
export type WireBinding = W.Response<W.Resource<W.BindingConfig>>;
export type WireAvailableSources = W.Response<
  W.Resource<W.Page<W.AvailableSource>>
>;
export type WireAvailableSource = W.Response<
  W.Resource<W.AvailableSourceDetail>
>;
export type WireRuntimeMetrics = W.Response<W.Resource<W.RuntimeMetrics>>;
export type WireGraph = W.Response<W.Resource<W.GraphBaseline>>;
export type WireNode = W.Response<W.Resource<W.NodeDetail>>;
export type WireCases = W.Response<W.Resource<W.Page<W.CaseSummary>>>;
export type WireCase = W.Response<W.Resource<W.CaseDetail>>;
export type WireAttempts = W.Response<W.Resource<W.Page<W.ModelAttempt>>>;
export type WireCaseMessages = W.Response<W.Resource<W.Page<W.MessageSummary>>>;
export type WireCandidates = W.Response<W.Resource<W.Page<W.Candidate>>>;
export type WireExecutions = W.Response<W.Resource<W.Page<W.ExecutionSummary>>>;
export type WireExecution = W.Response<W.Resource<W.ExecutionDetail>>;
export type WireOrders = W.Response<W.Resource<W.Page<W.OrderSummary>>>;
export type WireFills = W.Response<W.Resource<W.Page<W.Fill>>>;
export type WireCostFilters = W.Response<W.Resource<W.AuditFilters>>;
export type WireCostSummary = W.Response<W.Resource<W.CostSummary>>;
export type WireCostTrend = W.Response<W.Resource<W.CostTrend>>;
export type WireCostBreakdown = W.Response<W.Resource<W.CostBreakdown>>;
export type WireCostNodes = W.Response<W.Resource<W.Page<W.CostNodeRow>>>;
export type WireBindingWrite = W.Response<W.BindingConfig>;
export type WireBindingReceipt = W.Response<W.MutationReceipt>;
export type WireMonitoringTerms = W.Response<
  W.Resource<W.MonitoringTermsConfig>
>;
export type WireMonitoringTermsWrite = W.Response<W.MonitoringTermsConfig>;
export type WireMonitoringTermsValidation =
  W.Response<W.MonitoringTermsValidation>;

export type WireDeferredQueryTicket = W.DeferredQueryTicket;

export type WireCostReport = W.Response<W.Resource<W.CostReport>>;

export type WireTradingConfiguration = W.Response<W.Resource<W.TradingConfiguration>>;
export type WireTradingConfigurationWrite = W.Response<W.TradingConfiguration>;
export type WireTradingCapital = W.Response<W.Resource<W.TradingCapital>>;
export type WireTradingCapitalWrite = W.Response<W.TradingCapital>;
export type { MonitoringTermsRequest } from "@contract";

export type WireStartTickerRequest = W.StartTickerRequest;
