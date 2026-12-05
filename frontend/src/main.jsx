import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ListChecks,
} from "lucide-react";
import "./styles.css";
import {
  PanelHeader,
  ScanProgressBar,
  StatusStrip,
} from "./uiComponents.jsx";
import {
  AdvancedInputPanel,
  AdvancedPreviewPanel,
  ConfigToolbar,
} from "./advancedScanPanels.jsx";
import {
  buildAdvancedScanFilters,
  getAdvancedDisplayState,
  notWorthAnalysisDecision,
  validateAdvancedFilterValues,
} from "./workflowLogic.js";
import {
  basename,
  formatBytes,
  formatPercent,
} from "./mediaFormat.js";
import {
  formatPresetLabel,
  formatStatusLabel,
  isActiveRunStatus,
  isWorkerManagedActiveRun,
  runControlMessage,
  successSourcePathSet,
} from "./runStatus.js";
import {
  ANALYSIS_ENCODER,
  COMPARE_MODE_AB_LOOP,
  COMPARE_MODE_SIDE_BY_SIDE,
  ComparePreviewDialog,
  analysisStatusFromProgress,
  comparePreviewButtonKey,
  encoderLabel,
  parseCompareWindowInput,
  updateAnalysisProgress,
} from "./analysisComponents.jsx";
import {
  DetectedActions,
  QueuePanel,
  activeRunJobForPath,
} from "./queuePanels.jsx";
import { ScanTable } from "./DetectedTable.jsx";
import {
  ActivityPanel,
  applyCleanupResultToRuns,
  cleanupActionForJob,
  deleteOutputAvailableForJob,
  historyBusyKey,
  historyJobIdentity,
  upsertRunInHistory,
} from "./historyPanels.jsx";
import {
  analysisRecommendationCount,
  compactAnalysisForSession,
  hasAnalysisRows,
  markAnalysisNotWorth,
  mergeAnalysisResults,
  mergeManualCqRecommendation,
  mergeStreamedRecommendation,
  normalizeAnalysisResult,
  normalizeOutputDestination,
  planJobsMatchAnalysis,
  removeAlreadyTriedAnalysis,
  removeAnalysisForPath,
} from "./analysisState.js";
import {
  api,
  apiAnalyze,
  apiScan,
} from "./apiClient.js";

const ADVANCED_CONVERT_ONLY = true;
const DEFAULT_ADVANCED_RESOLUTION_BUCKETS = {
  "720": true,
  "1080": true,
  "4k": true,
  unknown: true,
};
const DEFAULT_ADVANCED_EXTENSIONS = {
  ".mp4": true,
  ".mkv": true,
  ".mov": true,
  ".wmv": true,
  ".avi": true,
};

function App() {
  const [paths, setPaths] = useState([]);
  const preset = "efficient";
  const [outputDestination, setOutputDestination] = useState("beside_original");
  const [autoReplaceHistory, setAutoReplaceHistory] = useState(false);
  const [outputRoot, setOutputRoot] = useState("");
  const [outputNames, setOutputNames] = useState({});
  const [scanResult, setScanResult] = useState(null);
  const [planResult, setPlanResult] = useState(null);
  const [analysisResult, setAnalysisResult] = useState(null);
  const [currentRun, setCurrentRun] = useState(null);
  const [historyRuns, setHistoryRuns] = useState([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(null);
  const [comparePreviewKey, setComparePreviewKey] = useState(null);
  const [compareDialog, setCompareDialog] = useState(null);
  const [compareDialogStatus, setCompareDialogStatus] = useState(null);
  const [manualCqInputs, setManualCqInputs] = useState({});
  const [manualCqBusyKey, setManualCqBusyKey] = useState(null);
  const [advancedFolder, setAdvancedFolder] = useState("");
  const [advancedIncludeSubfolders, setAdvancedIncludeSubfolders] = useState(true);
  const [advancedMaxSizeGb, setAdvancedMaxSizeGb] = useState("");
  const [advancedMinSizeGb, setAdvancedMinSizeGb] = useState("");
  const [advancedMinSizePerMinute, setAdvancedMinSizePerMinute] = useState("");
  const [advancedResolutionBuckets, setAdvancedResolutionBuckets] = useState(
    () => ({ ...DEFAULT_ADVANCED_RESOLUTION_BUCKETS }),
  );
  const [advancedExtensions, setAdvancedExtensions] = useState(
    () => ({ ...DEFAULT_ADVANCED_EXTENSIONS }),
  );
  const [advancedSkipHevc, setAdvancedSkipHevc] = useState(true);
  const [advancedSkipAv1, setAdvancedSkipAv1] = useState(true);
  const [advancedHideNotWorth, setAdvancedHideNotWorth] = useState(false);
  const [advancedPreview, setAdvancedPreview] = useState(null);
  const [advancedPreviewStale, setAdvancedPreviewStale] = useState(false);
  const [scanProgress, setScanProgress] = useState(null);
  const [analysisProgress, setAnalysisProgress] = useState({});
  const [analysisRunning, setAnalysisRunning] = useState(false);
  const [analysisCanceling, setAnalysisCanceling] = useState(false);
  const [analysisPauseAfterCurrent, setAnalysisPauseAfterCurrent] = useState(false);
  const [analysisQueuePaused, setAnalysisQueuePaused] = useState(false);
  const analysisStreamActiveRef = useRef(false);
  const analysisBatchPathsRef = useRef(new Set());
  const analysisResultRef = useRef(null);
  const scanResultRef = useRef(null);
  const planRequestSeqRef = useRef(0);
  const scanAbortRef = useRef(null);
  const observedRunSuccessRef = useRef({ runId: null, paths: new Set() });
  const runMutationSeqRef = useRef(0);
  const [pendingManualAnalysisPaths, setPendingManualAnalysisPaths] = useState(() => []);
  const [completedPaths, setCompletedPaths] = useState(() => new Set());
  const [selectedAnalysisPaths, setSelectedAnalysisPaths] = useState(() => new Set());
  const [sessionReady, setSessionReady] = useState(false);

  const outputMode = outputDestination;

  const advancedFilterOptions = useMemo(
    () => ({
      minSizeGb: advancedMinSizeGb,
      maxSizeGb: advancedMaxSizeGb,
      minSizePerMinute: advancedMinSizePerMinute,
      resolutionBuckets: advancedResolutionBuckets,
      extensions: advancedExtensions,
      skipHevc: advancedSkipHevc,
      skipAv1: advancedSkipAv1,
      hideNotWorth: advancedHideNotWorth,
    }),
    [
      advancedMinSizeGb,
      advancedMaxSizeGb,
      advancedMinSizePerMinute,
      advancedResolutionBuckets,
      advancedExtensions,
      advancedSkipHevc,
      advancedSkipAv1,
      advancedHideNotWorth,
    ],
  );

  const analysisStale = Boolean(analysisResult && analysisResult.preset !== preset);
  const activeAnalysisResult = analysisStale ? null : analysisResult;

  useEffect(() => {
    analysisResultRef.current = analysisResult;
  }, [analysisResult]);

  function updateAnalysisResult(nextAnalysis) {
    analysisResultRef.current = nextAnalysis;
    setAnalysisResult(nextAnalysis);
    return nextAnalysis;
  }

  function updateScanResult(nextScanOrUpdater) {
    const nextScan = typeof nextScanOrUpdater === "function"
      ? nextScanOrUpdater(scanResultRef.current)
      : nextScanOrUpdater;
    scanResultRef.current = nextScan;
    setScanResult(nextScan);
    return nextScan;
  }

  const selectedSettings = useMemo(
    () => ({
      preset,
      output_mode: outputMode,
      output_root: outputDestination === "output_folder" ? outputRoot || null : null,
      output_names: outputNames,
    }),
    [
      preset,
      outputMode,
      outputDestination,
      outputRoot,
      outputNames,
    ],
  );

  const detectedItems = scanResult?.items ?? [];
  const queuedPaths = useMemo(
    () => new Set(detectedItems.filter((item) => item.action === "convert").map((item) => item.path)),
    [detectedItems],
  );
  const advancedDisplayState = useMemo(
    () => advancedPreview
      ? getAdvancedDisplayState(
          advancedPreview,
          advancedFilterOptions,
          ADVANCED_CONVERT_ONLY,
          queuedPaths,
        )
      : {
          displayItems: [],
          convertCount: 0,
          unqueuedConvertCount: 0,
          filteredOutCount: 0,
          skippedHiddenCount: 0,
          notWorthHiddenCount: 0,
        },
    [advancedFilterOptions, advancedPreview, queuedPaths],
  );
  const convertCount = detectedItems.filter((item) => item.action === "convert").length;
  const skipCount = detectedItems.filter((item) => item.action === "skip").length;
  const errorCount = detectedItems.filter((item) => item.action === "error").length;
  const jobCount = planResult?.jobs?.length ?? 0;
  const queueRunning = Boolean(currentRun && isActiveRunStatus(currentRun.status));
  const activeQueueSources = useMemo(
    () => new Set(queueRunning ? (currentRun?.jobs ?? []).map((job) => job.source_path) : []),
    [currentRun, queueRunning],
  );
  const pendingJobCount =
    planResult?.jobs?.filter((job) => !activeQueueSources.has(job.source_path)).length ?? 0;
  const planImpact = planResult?.summary?.impact ?? null;
  const planImpactLabel = useMemo(() => {
    if (!planImpact || !pendingJobCount) {
      return "";
    }
    const parts = [];
    if (planImpact.total_original_size_bytes) {
      parts.push(formatBytes(planImpact.total_original_size_bytes));
    }
    if (
      planImpact.estimated_savings_ratio !== null
      && planImpact.estimated_savings_ratio !== undefined
    ) {
      parts.push(
        `~${formatPercent(Number(planImpact.estimated_savings_ratio) * 100)} est. savings`,
      );
    } else if (planImpact.estimated_savings_bytes) {
      parts.push(`~${formatBytes(planImpact.estimated_savings_bytes)} est. savings`);
    }
    return parts.join(" · ");
  }, [pendingJobCount, planImpact]);
  const planBlocked =
    outputDestination === "output_folder" && !outputRoot.trim();
  const selectedAnalysisCount = useMemo(() => {
    const validPaths = new Set(detectedItems.filter((item) => item.action === "convert").map((item) => item.path));
    return [...selectedAnalysisPaths].filter((path) => validPaths.has(path)).length;
  }, [detectedItems, selectedAnalysisPaths]);
  const selectedStartCount = useMemo(() => {
    const selected = selectedAnalysisPaths;
    return (planResult?.jobs ?? []).filter(
      (job) => selected.has(job.source_path) && !activeQueueSources.has(job.source_path),
    ).length;
  }, [activeQueueSources, planResult, selectedAnalysisPaths]);
  const pendingManualAnalysisSet = useMemo(
    () => new Set(pendingManualAnalysisPaths),
    [pendingManualAnalysisPaths],
  );

  useEffect(() => {
    let cancelled = false;
    (async () => {
      let startupMessage = "";
      try {
        const session = await api("/session");
        if (cancelled) {
          return;
        }
        if (session.warning) {
          startupMessage = session.warning;
        }
        const ui = session.ui ?? {};
        const advanced = ui.advanced ?? {};
        if (Array.isArray(ui.paths)) {
          setPaths(ui.paths);
        }
        setAutoReplaceHistory(ui.auto_replace_history === true || ui.replace_after_validation === true);
        setOutputDestination(normalizeOutputDestination(ui.output_destination));
        if (typeof ui.output_root === "string") {
          setOutputRoot(ui.output_root);
        }
        if (ui.output_names && typeof ui.output_names === "object") {
          setOutputNames(ui.output_names);
        }
        if (typeof advanced.folder === "string") {
          setAdvancedFolder(advanced.folder);
        }
        if (typeof advanced.include_subfolders === "boolean") {
          setAdvancedIncludeSubfolders(advanced.include_subfolders);
        }
        if (typeof advanced.max_size_gb === "string") {
          setAdvancedMaxSizeGb(advanced.max_size_gb);
        }
        if (typeof advanced.min_size_gb === "string") {
          setAdvancedMinSizeGb(advanced.min_size_gb);
        }
        if (typeof advanced.min_size_per_minute === "string") {
          setAdvancedMinSizePerMinute(advanced.min_size_per_minute);
        }
        if (advanced.resolution_buckets && typeof advanced.resolution_buckets === "object") {
          setAdvancedResolutionBuckets({
            ...DEFAULT_ADVANCED_RESOLUTION_BUCKETS,
            ...advanced.resolution_buckets,
          });
        }
        if (advanced.extensions && typeof advanced.extensions === "object") {
          setAdvancedExtensions({
            ...DEFAULT_ADVANCED_EXTENSIONS,
            ...advanced.extensions,
          });
        }
        if (typeof advanced.skip_hevc === "boolean") {
          setAdvancedSkipHevc(advanced.skip_hevc);
        }
        if (typeof advanced.skip_av1 === "boolean") {
          setAdvancedSkipAv1(advanced.skip_av1);
        }
        if (typeof advanced.hide_not_worth === "boolean") {
          setAdvancedHideNotWorth(advanced.hide_not_worth);
        }
        if (advanced.preview) {
          setAdvancedPreview(advanced.preview);
        }
        if (typeof advanced.preview_stale === "boolean") {
          setAdvancedPreviewStale(advanced.preview_stale);
        }
        if (session.scan_result) {
          updateScanResult(session.scan_result);
        }
        if (session.plan_result) {
          setPlanResult(session.plan_result);
        }
        if (session.analysis_result) {
          const restoredAnalysis = normalizeAnalysisResult(session.analysis_result);
          if (restoredAnalysis.preset === preset) {
            updateAnalysisResult(restoredAnalysis);
          }
        }
        await restoreAnalysisStatus();
      } catch (error) {
        if (!cancelled) {
          startupMessage = `Session restore skipped: ${error.message}`;
        }
      }
      try {
        const active = await restoreActiveRunFromWorker();
        if (!cancelled && active) {
          setCurrentRun(active);
        }
      } catch (error) {
        if (!cancelled) {
          startupMessage = startupMessage
            ? `${startupMessage}; active queue restore skipped: ${error.message}`
            : `Active queue restore skipped: ${error.message}`;
        }
      }
      try {
        const history = await refreshHistory();
        if (!cancelled) {
          const active = (history.runs ?? []).find(isWorkerManagedActiveRun);
          if (active) {
            setCurrentRun(active);
          }
        }
      } catch (error) {
        if (!cancelled) {
          setMessage(startupMessage ? `${startupMessage}; ${error.message}` : error.message);
        }
      } finally {
        if (!cancelled) {
          if (startupMessage) {
            setMessage(startupMessage);
          }
          setSessionReady(true);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  async function restoreActiveRunFromWorker() {
    const worker = await api("/worker/status");
    const activeRunId = worker?.active_run_id;
    if (!activeRunId) {
      return null;
    }
    const run = await api(`/run/${activeRunId}`);
    return isWorkerManagedActiveRun(run) ? run : null;
  }

  useEffect(() => {
    if (!sessionReady) {
      return;
    }
    const timeout = window.setTimeout(() => {
      const sessionAnalysisResult = hasAnalysisRows(analysisResult)
        ? compactAnalysisForSession(analysisResult)
        : null;
      api("/session", {
        method: "PUT",
        body: {
          scan_result: scanResult,
          plan_result: planResult,
          analysis_result: sessionAnalysisResult,
          ui: {
            paths,
            preset,
            output_destination: outputDestination,
            auto_replace_history: autoReplaceHistory,
            output_root: outputRoot,
            output_names: outputNames,
            activity_tab: "history",
            advanced: {
              folder: advancedFolder,
              include_subfolders: advancedIncludeSubfolders,
              max_size_gb: advancedMaxSizeGb,
              min_size_gb: advancedMinSizeGb,
              min_size_per_minute: advancedMinSizePerMinute,
              resolution_buckets: advancedResolutionBuckets,
              extensions: advancedExtensions,
              skip_hevc: advancedSkipHevc,
              skip_av1: advancedSkipAv1,
              hide_not_worth: advancedHideNotWorth,
              // Backend compact_scan_result slims items; keep inventory across refresh.
              preview: advancedPreview,
              preview_stale: advancedPreviewStale,
            },
          },
        },
      }).catch((error) => setMessage(error.message));
    }, 500);
    return () => window.clearTimeout(timeout);
  }, [
    sessionReady,
    paths,
    preset,
    outputDestination,
    autoReplaceHistory,
    outputRoot,
    outputNames,
    advancedFolder,
    advancedIncludeSubfolders,
    advancedMaxSizeGb,
    advancedMinSizeGb,
    advancedMinSizePerMinute,
    advancedResolutionBuckets,
    advancedExtensions,
    advancedSkipHevc,
    advancedSkipAv1,
    advancedHideNotWorth,
    advancedPreview,
    advancedPreviewStale,
    scanResult,
    planResult,
    analysisResult,
  ]);

  useEffect(() => {
    if (!scanResult) {
      return;
    }
    const timeout = window.setTimeout(() => {
      buildPlan(scanResult).catch((error) => setMessage(error.message));
    }, 150);
    return () => window.clearTimeout(timeout);
  }, [selectedSettings, scanResult]);

  useEffect(() => {
    if (!analysisRunning) {
      return;
    }
    const interval = window.setInterval(() => {
      restoreAnalysisStatus().catch((error) => setMessage(error.message));
    }, 1500);
    return () => window.clearInterval(interval);
  }, [analysisRunning, preset, scanResult, planBlocked]);

  useEffect(() => {
    if (analysisRunning || analysisQueuePaused || !pendingManualAnalysisPaths.length) {
      return;
    }
    const pathsToAnalyze = pendingManualAnalysisPaths;
    runManualAnalysis(pathsToAnalyze, { label: "Analyzing queued" });
  }, [analysisQueuePaused, analysisRunning, pendingManualAnalysisPaths]);

  useEffect(() => {
    if (!analysisRunning || !scanResult) {
      return;
    }
    const currentBatch = analysisBatchPathsRef.current;
    const existingBySource = activeAnalysisResult?.by_source ?? {};
    const missingPaths = (scanResult.items ?? [])
      .filter((item) => item.action === "convert")
      .map((item) => item.path)
      .filter((path) => (
        path
        && !existingBySource[path]
        && !currentBatch.has(path)
        && !pendingManualAnalysisSet.has(path)
      ));
    if (!missingPaths.length) {
      return;
    }
    queueManualAnalysis(missingPaths);
    setMessage(
      `Queued ${missingPaths.length === 1 ? basename(missingPaths[0]) : `${missingPaths.length} files`} for analysis`,
    );
  }, [activeAnalysisResult, analysisRunning, pendingManualAnalysisSet, scanResult]);

  useEffect(() => {
    if (!currentRun || !isActiveRunStatus(currentRun.status)) {
      observedRunSuccessRef.current = { runId: null, paths: new Set() };
      return;
    }
    if (observedRunSuccessRef.current.runId !== currentRun.id) {
      observedRunSuccessRef.current = {
        runId: currentRun.id,
        paths: successSourcePathSet(currentRun),
      };
    }
  }, [currentRun?.id, currentRun?.status]);

  useEffect(() => {
    if (!currentRun || !isActiveRunStatus(currentRun.status)) {
      return;
    }
    let cancelled = false;
    let activeRefresh = null;
    const runId = currentRun.id;
    const refreshCurrentRun = async ({ force = false } = {}) => {
      if (document.visibilityState === "hidden") {
        return;
      }
      if (activeRefresh) {
        if (!force) {
          return;
        }
        activeRefresh.abort();
      }
      const controller = new AbortController();
      activeRefresh = controller;
      try {
        const mutationSeq = runMutationSeqRef.current;
        const run = await api(`/run/${runId}`, { signal: controller.signal });
        if (cancelled || run?.id !== runId || mutationSeq !== runMutationSeqRef.current) {
          return;
        }
        setCurrentRun(run);
        // Keep history in sync from the polled run instead of re-fetching the full
        // GET /history payload on every completion.
        setHistoryRuns((runs) => upsertRunInHistory(runs, run));
        const completedJobPaths = [...successSourcePathSet(run)];
        const observed = observedRunSuccessRef.current.runId === run.id
          ? observedRunSuccessRef.current.paths
          : new Set(completedJobPaths);
        const newlyCompletedPaths = completedJobPaths.filter((path) => !observed.has(path));
        observedRunSuccessRef.current = { runId: run.id, paths: new Set(completedJobPaths) };
        if (newlyCompletedPaths.length) {
          setCompletedPaths((existing) => {
            const next = new Set(existing);
            for (const path of newlyCompletedPaths) {
              next.add(path);
            }
            return next;
          });
        }
        if (!isActiveRunStatus(run.status)) {
          const staleJob = (run.jobs ?? []).find(
            (job) => job.operator_message?.kind === "stale_source" || /changed since plan/i.test(job.reason || ""),
          );
          const lowSavings = (run.jobs ?? []).find(
            (job) => job.cleanup_state === "not_enough_savings" || job.operator_message?.kind === "not_enough_savings",
          );
          if (staleJob) {
            const label = staleJob.operator_message?.label
              || "Source file changed since plan — re-scan before transcoding";
            setMessage(label);
          } else if (lowSavings) {
            setMessage(
              lowSavings.operator_message?.label
                || "Not enough savings to replace the original",
            );
          } else {
            setMessage(`Queue ${formatStatusLabel(run.status)}`);
          }
          setCompletedPaths((existing) => {
            const next = new Set(existing);
            for (const job of run.jobs ?? []) {
              if (job.status === "success") {
                next.add(job.source_path);
              }
            }
            return next;
          });
          setCurrentRun(null);
        }
      } catch (error) {
        if (!cancelled && error.name !== "AbortError") {
          setMessage(error.message);
        }
      } finally {
        if (activeRefresh === controller) {
          activeRefresh = null;
        }
      }
    };
    let wakeTimer = null;
    const refreshWhenVisible = () => {
      if (document.visibilityState !== "visible") {
        return;
      }
      // Coalesce focus and visibility events after a background tab wakes.
      if (wakeTimer) {
        window.clearTimeout(wakeTimer);
      }
      wakeTimer = window.setTimeout(() => {
        wakeTimer = null;
        refreshCurrentRun({ force: true });
      }, 200);
    };
    const interval = window.setInterval(refreshCurrentRun, 2500);
    document.addEventListener("visibilitychange", refreshWhenVisible);
    window.addEventListener("focus", refreshWhenVisible);
    return () => {
      cancelled = true;
      activeRefresh?.abort();
      window.clearInterval(interval);
      if (wakeTimer) {
        window.clearTimeout(wakeTimer);
      }
      document.removeEventListener("visibilitychange", refreshWhenVisible);
      window.removeEventListener("focus", refreshWhenVisible);
    };
  }, [currentRun?.id, currentRun?.status]);

  // One coalesced history refresh when the tab wakes while idle (no active poll).
  useEffect(() => {
    if (currentRun && isActiveRunStatus(currentRun.status)) {
      return undefined;
    }
    let timer = null;
    let inFlight = null;
    const onWake = () => {
      if (document.visibilityState !== "visible") {
        return;
      }
      if (timer) {
        window.clearTimeout(timer);
      }
      timer = window.setTimeout(async () => {
        timer = null;
        if (inFlight) {
          return;
        }
        inFlight = refreshHistory().catch((error) => {
          setMessage(error.message);
        });
        try {
          await inFlight;
        } finally {
          inFlight = null;
        }
      }, 250);
    };
    document.addEventListener("visibilitychange", onWake);
    window.addEventListener("focus", onWake);
    return () => {
      if (timer) {
        window.clearTimeout(timer);
      }
      document.removeEventListener("visibilitychange", onWake);
      window.removeEventListener("focus", onWake);
    };
  }, [currentRun?.id, currentRun?.status]);

  function mergePaths(existing, nextPaths) {
    return [...new Set([...existing, ...nextPaths.filter(Boolean)])];
  }

  function mergeScanItems(existingScan, newItems) {
    if (!newItems?.length) {
      return existingScan;
    }
    const itemMap = new Map();
    for (const item of existingScan?.items ?? []) {
      itemMap.set(item.path, item);
    }
    for (const item of newItems) {
      itemMap.set(item.path, item);
    }
    return {
      ...(existingScan ?? {}),
      items: [...itemMap.values()],
    };
  }

  function ensureScanResultShell(scan, fallbacks = {}) {
    const items = scan?.items ?? [];
    const rootPaths = [...new Set(items.map((item) => item.root_path).filter(Boolean))];
    const inputPaths = scan?.input_paths?.length
      ? scan.input_paths
      : fallbacks.input_paths?.length
        ? fallbacks.input_paths
        : rootPaths;

    return {
      input_paths: inputPaths,
      include_subfolders: scan?.include_subfolders ?? fallbacks.include_subfolders ?? true,
      skip_hevc: scan?.skip_hevc ?? fallbacks.skip_hevc ?? true,
      skip_av1: scan?.skip_av1 ?? fallbacks.skip_av1 ?? true,
      created_at: scan?.created_at ?? fallbacks.created_at,
      filters: scan?.filters ?? fallbacks.filters ?? null,
      filter_summary: scan?.filter_summary ?? fallbacks.filter_summary ?? null,
      items,
    };
  }

  function setOutputName(sourcePath, name) {
    setOutputNames((existing) => {
      if (!name.trim()) {
        if (!Object.hasOwn(existing, sourcePath)) {
          return existing;
        }
        const next = { ...existing };
        delete next[sourcePath];
        return next;
      }
      return { ...existing, [sourcePath]: name };
    });
  }

  function selectAnalysisCq(sourcePath, qualityValue, encoder) {
    unlockCompletedPaths([sourcePath]);
    const currentAnalysis = analysisResultRef.current ?? activeAnalysisResult;
    const currentRecommendation = currentAnalysis?.by_source?.[sourcePath];
    if (!currentRecommendation) {
      return;
    }
    const candidate = (currentRecommendation.candidates ?? []).find(
      (item) => Number(item?.quality_value) === Number(qualityValue)
        && String(item?.encoder || ANALYSIS_ENCODER) === String(encoder || ANALYSIS_ENCODER),
    );
    const nextRecommendation = {
      ...currentRecommendation,
      status: "recommended",
      recommended_cq: Number(qualityValue),
      recommended_encoder: candidate?.encoder || encoder || ANALYSIS_ENCODER,
      estimated_output_size_bytes: candidate?.estimated_output_size_bytes ?? currentRecommendation.estimated_output_size_bytes,
      estimated_savings_bytes: candidate?.estimated_savings_bytes ?? currentRecommendation.estimated_savings_bytes,
      estimated_savings_ratio: candidate?.estimated_savings_ratio ?? currentRecommendation.estimated_savings_ratio,
      manual_selected: true,
      reason: `Selected ${encoderLabel(candidate?.encoder || encoder)} CQ ${qualityValue}`,
    };
    const nextAnalysisResult = updateAnalysisResult(
      mergeManualCqRecommendation(currentAnalysis, nextRecommendation, preset),
    );
    if (scanResult && !planBlocked && nextAnalysisResult) {
      buildPlan(scanResult, nextAnalysisResult).catch((error) => setMessage(error.message));
    }
    if (scanResult) {
      api("/analysis-decisions/record", {
        method: "POST",
        body: {
          scan_result: scanResult,
          preset,
          encoder: ANALYSIS_ENCODER,
          recommendation: nextRecommendation,
        },
      }).catch((error) => setMessage(`Analysis cache update failed: ${error.message}`));
    }
  }

  function setManualCqInput(sourcePath, value) {
    setManualCqInputs((existing) => ({ ...existing, [sourcePath]: value }));
  }

  async function analyzeManualCq(sourcePath) {
    const rawValue = manualCqInputs[sourcePath];
    const qualityValue = Number.parseInt(String(rawValue ?? ""), 10);
    if (!sourcePath || !Number.isFinite(qualityValue)) {
      setMessage("Enter a CQ value first");
      return;
    }
    if (qualityValue < 20 || qualityValue > 50) {
      setMessage("CQ must be between 20 and 50");
      return;
    }
    if (manualCqBusyKey) {
      setMessage("Already analyzing a manual CQ");
      return;
    }
    if (!scanResult) {
      setMessage("Scan before analyzing a manual CQ");
      return;
    }
    const currentRecommendation = activeAnalysisResult?.by_source?.[sourcePath];
    setManualCqBusyKey(sourcePath);
    setMessage(`Analyzing CQ ${qualityValue} for ${basename(sourcePath)}`);
    try {
      const response = await api("/analyze/cq", {
        method: "POST",
        body: {
          scan_result: scanResult,
          source_path: sourcePath,
          quality_value: qualityValue,
          preset,
          encoder: ANALYSIS_ENCODER,
          recommendation: currentRecommendation ?? null,
        },
      });
      const recommendation = response.recommendation;
      const mergedResult = updateAnalysisResult(
        mergeManualCqRecommendation(
          analysisResultRef.current ?? activeAnalysisResult,
          recommendation,
          preset,
        ),
      );
      unlockCompletedPaths([sourcePath]);
      if (!planBlocked && mergedResult) {
        await buildPlan(scanResult, mergedResult);
      }
      setMessage(`Selected CQ ${qualityValue} for ${basename(sourcePath)}`);
    } catch (error) {
      setMessage(`Manual CQ analysis failed: ${error.message}`);
    } finally {
      setManualCqBusyKey(null);
    }
  }

  async function useManualCq(sourcePath) {
    const rawValue = manualCqInputs[sourcePath];
    const qualityValue = Number.parseInt(String(rawValue ?? ""), 10);
    if (!sourcePath || !Number.isFinite(qualityValue)) {
      setMessage("Enter a CQ value first");
      return;
    }
    if (qualityValue < 20 || qualityValue > 50) {
      setMessage("CQ must be between 20 and 50");
      return;
    }
    if (!scanResult) {
      setMessage("Scan before choosing a manual CQ");
      return;
    }
    const recommendation = {
      source_path: sourcePath,
      status: "recommended",
      preset,
      recommended_cq: qualityValue,
      recommended_encoder: ANALYSIS_ENCODER,
      manual_selected: true,
      reason: `Manual ${encoderLabel(ANALYSIS_ENCODER)} CQ ${qualityValue}`,
      candidates: [
        {
          quality_value: qualityValue,
          encoder: ANALYSIS_ENCODER,
        },
      ],
    };
    const mergedResult = updateAnalysisResult(
      mergeManualCqRecommendation(
        analysisResultRef.current ?? activeAnalysisResult,
        recommendation,
        preset,
      ),
    );
    unlockCompletedPaths([sourcePath]);
    if (!planBlocked && mergedResult) {
      await buildPlan(scanResult, mergedResult);
    }
    api("/analysis-decisions/record", {
      method: "POST",
      body: {
        scan_result: scanResult,
        preset,
        encoder: ANALYSIS_ENCODER,
        recommendation,
      },
    }).catch((error) => setMessage(`Analysis cache update failed: ${error.message}`));
    setMessage(`Using CQ ${qualityValue} for ${basename(sourcePath)}`);
  }

  function toggleAnalysisSelection(path) {
    setSelectedAnalysisPaths((existing) => {
      const next = new Set(existing);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      return next;
    });
  }

  function setAllAnalysisSelection(pathsToSelect, selected) {
    setSelectedAnalysisPaths((existing) => {
      const next = new Set(existing);
      for (const path of pathsToSelect) {
        if (selected) {
          next.add(path);
        } else {
          next.delete(path);
        }
      }
      return next;
    });
  }

  function queueManualAnalysis(pathsToAnalyze) {
    const paths = pathsToAnalyze.filter(Boolean);
    if (!paths.length) {
      return;
    }
    setPendingManualAnalysisPaths((existing) => {
      const next = [...existing];
      for (const path of paths) {
        if (!next.includes(path)) {
          next.push(path);
        }
      }
      return next;
    });
  }

  function unlockCompletedPaths(pathsToUnlock) {
    const targets = new Set(pathsToUnlock.filter(Boolean));
    if (!targets.size) {
      return;
    }
    setCompletedPaths((existing) => {
      let changed = false;
      const next = new Set(existing);
      for (const path of targets) {
        if (next.delete(path)) {
          changed = true;
        }
      }
      return changed ? next : existing;
    });
  }

  async function removeInput(path) {
    const activeJob = activeRunJobForPath(currentRun, path);
    if (activeJob?.status === "running") {
      setMessage("That file is transcoding now. Pause or cancel the queue first.");
      return;
    }
    if (activeJob?.status === "queued") {
      try {
        await removeQueuedJob(activeJob);
      } catch (_error) {
        return;
      }
    }
    removeInputLocal(path, activeJob?.status === "queued" ? "Removed from queue" : "Removed input");
  }

  function removeInputLocal(path, message = "Removed input") {
    setPendingManualAnalysisPaths((existing) => existing.filter((item) => item !== path));
    setSelectedAnalysisPaths((existing) => {
      if (!existing.has(path)) {
        return existing;
      }
      const next = new Set(existing);
      next.delete(path);
      return next;
    });
    setPaths((existing) => existing.filter((item) => item !== path));
    setCompletedPaths((existing) => {
      if (!existing.has(path)) {
        return existing;
      }
      const next = new Set(existing);
      next.delete(path);
      return next;
    });
    setOutputNames((existing) => {
      const next = { ...existing };
      delete next[path];
      return next;
    });
    const nextAnalysis = removeAnalysisForPath(analysisResultRef.current ?? activeAnalysisResult, path);
    updateAnalysisResult(nextAnalysis);
    updateScanResult((existing) => {
      if (!existing) {
        return existing;
      }
      const items = existing.items.filter((item) => item.path !== path);
      return items.length ? { ...existing, items } : null;
    });
    setPlanResult((existing) => {
      if (!existing) {
        return existing;
      }
      const jobs = existing.jobs.filter((job) => job.source_path !== path);
      const skipped = existing.skipped.filter((item) => item.path !== path);
      return jobs.length || skipped.length ? { ...existing, jobs, skipped } : null;
    });
    setMessage(message);
  }

  async function removeQueuedJob(job) {
    if (!currentRun || !job?.job_id) {
      return;
    }
    const busyKey = `remove-queue-${job.job_id}`;
    setBusy(busyKey);
    try {
      runMutationSeqRef.current += 1;
      const run = await api(`/run/${currentRun.id}/jobs/${job.job_id}/remove`, { method: "POST" });
      setCurrentRun(isWorkerManagedActiveRun(run) ? run : null);
      if (!isActiveRunStatus(run.status)) {
        await refreshHistory();
      }
      setMessage(`Removed ${basename(job.source_path)} from queue`);
    } catch (error) {
      setMessage(
        /404|not found/i.test(error.message)
          ? "Queue remove needs a backend restart after the current transcode"
          : error.message,
      );
      throw error;
    } finally {
      setBusy((current) => (current === busyKey ? null : current));
    }
  }

  function clearDetectedList() {
    setPaths([]);
    updateScanResult(null);
    setPlanResult(null);
    updateAnalysisResult(null);
    setOutputNames({});
    setCompletedPaths(new Set());
    setSelectedAnalysisPaths(new Set());
    setPendingManualAnalysisPaths([]);
    setAnalysisQueuePaused(false);
    setMessage("Transcode list cleared");
  }

  async function pickFolder({ forOutput = false } = {}) {
    setBusy(forOutput ? "pick-output" : "pick-folder");
    try {
      const result = await api("/dialog/folder", { method: "POST" });
      const picked = result.paths?.[0];
      if (result.canceled) {
        setMessage("Canceled");
      } else if (forOutput && picked) {
        setOutputRoot(picked);
        setOutputDestination("output_folder");
      } else if (picked) {
        setAdvancedFolder(picked);
        setAdvancedPreview(null);
        setAdvancedPreviewStale(false);
        setMessage("Folder selected; preview with filters");
      }
      if (!picked && !result.canceled) {
        setMessage("No folder selected");
      }
    } catch (error) {
      setMessage(`Folder picker failed: ${error.message}`);
    } finally {
      setBusy(null);
    }
  }

  async function previewAdvancedScan() {
    if (!advancedFolder.trim()) {
      setMessage("Choose a folder first");
      return;
    }
    const controller = new AbortController();
    scanAbortRef.current = controller;
    setBusy("advanced-preview");
    setScanProgress({ phase: "probing", done: 0, total: 0 });
    setMessage("Building folder inventory");
    try {
      const result = await apiScan({
        paths: [advancedFolder.trim()],
        include_subfolders: advancedIncludeSubfolders,
        skip_hevc: false,
        skip_av1: false,
        preview: true,
        preset,
        encoder: ANALYSIS_ENCODER,
      }, setScanProgress, { signal: controller.signal });
      setAdvancedPreview(result);
      setAdvancedPreviewStale(false);
      const filterOptions = {
        minSizeGb: advancedMinSizeGb,
        maxSizeGb: advancedMaxSizeGb,
        minSizePerMinute: advancedMinSizePerMinute,
        resolutionBuckets: advancedResolutionBuckets,
        extensions: advancedExtensions,
        skipHevc: advancedSkipHevc,
        skipAv1: advancedSkipAv1,
        hideNotWorth: advancedHideNotWorth,
      };
      const {
        convertCount,
        filteredOutCount,
        skippedHiddenCount,
        notWorthHiddenCount,
      } = getAdvancedDisplayState(result, filterOptions, ADVANCED_CONVERT_ONLY, queuedPaths);
      const parts = [`Preview: ${convertCount} To Transcode`];
      if (filteredOutCount) {
        parts.push(`${filteredOutCount} Filtered Out`);
      }
      if (skippedHiddenCount) {
        parts.push(`${skippedHiddenCount} Skipped Hidden`);
      }
      if (notWorthHiddenCount) {
        parts.push(`${notWorthHiddenCount} Not Worth Hidden`);
      }
      setMessage(parts.join(" · "));
    } catch (error) {
      setMessage(controller.signal.aborted ? "Scan canceled" : error.message);
    } finally {
      if (scanAbortRef.current === controller) {
        scanAbortRef.current = null;
      }
      setBusy((current) => (current === "advanced-preview" ? null : current));
      setScanProgress(null);
    }
  }

  async function addAdvancedItemsToQueue(items) {
    const convertItems = items.filter((item) => item.action === "convert");
    if (!convertItems.length) {
      setMessage("No transcode targets to add");
      return;
    }
    const filePaths = convertItems.map((item) => item.path);
    unlockCompletedPaths(filePaths);
    const mergedScan = ensureScanResultShell(mergeScanItems(scanResult, convertItems), {
      input_paths: advancedPreview?.input_paths?.length
        ? advancedPreview.input_paths
        : advancedFolder.trim()
          ? [advancedFolder.trim()]
          : [],
      include_subfolders: advancedPreview?.include_subfolders ?? advancedIncludeSubfolders,
      skip_hevc: advancedSkipHevc,
      skip_av1: advancedSkipAv1,
      created_at: advancedPreview?.created_at,
      filters: buildAdvancedScanFilters({
        minSizeGb: advancedMinSizeGb,
        maxSizeGb: advancedMaxSizeGb,
        minSizePerMinute: advancedMinSizePerMinute,
        resolutionBuckets: advancedResolutionBuckets,
        extensions: advancedExtensions,
        convertOnly: ADVANCED_CONVERT_ONLY,
      }),
    });
    setPaths((existing) => mergePaths(existing, filePaths));
    updateScanResult(mergedScan);
    try {
      const restored = await restoreAndApplyCachedAnalysis(mergedScan, activeAnalysisResult);
      if (!restored) {
        await buildPlan(mergedScan);
      }
      if (convertItems.length === 1) {
        setMessage(
          restored
            ? `Added ${basename(convertItems[0].path)} with cached analysis`
            : `Added ${basename(convertItems[0].path)} to transcode queue`,
        );
      } else {
        setMessage(
          restored
            ? `Added ${convertItems.length} files; restored cached analysis where available`
            : `Added ${convertItems.length} files to transcode queue`,
        );
      }
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function applyAdvancedSelection() {
    if (!advancedPreview?.items?.length) {
      setMessage("Preview a filtered scan first");
      return;
    }
    if (advancedPreviewStale) {
      setMessage("Folder scope changed. Run Preview Scan again.");
      return;
    }
    const filterError = validateAdvancedFilterValues(
      advancedMinSizeGb,
      advancedMaxSizeGb,
      advancedMinSizePerMinute,
    );
    if (filterError) {
      setMessage(filterError);
      return;
    }
    const { displayItems: visibleItems } = advancedDisplayState;
    const convertItems = visibleItems
      .filter((item) => item.action === "convert")
      .filter((item) => !notWorthAnalysisDecision(item))
      .filter((item) => !queuedPaths.has(item.path));
    if (!convertItems.length) {
      setMessage(
        visibleItems.some((item) => item.action === "convert")
          ? "All matching files are already queued or marked not worth"
          : "No transcode targets matched your filters",
      );
      return;
    }
    await addAdvancedItemsToQueue(convertItems);
  }

  async function markPreviewItemNotWorth(item) {
    if (!item?.path) {
      return;
    }
    const busyKey = `mark-not-worth-${item.path}`;
    setBusy(busyKey);
    try {
      const result = await api("/analysis-decisions/not-worth", {
        method: "POST",
        body: {
          path: item.path,
          preset,
          encoder: ANALYSIS_ENCODER,
          reason: "Manually marked not worth",
        },
      });
      const decision = result.decision ?? {
        status: "not_worth",
        preset,
        encoder: ANALYSIS_ENCODER,
        reason: "Manually marked not worth",
      };
      setAdvancedPreview((current) => {
        if (!current?.items) {
          return current;
        }
        return {
          ...current,
          items: current.items.map((candidate) =>
            candidate.path === item.path
              ? { ...candidate, analysis_decision: decision }
              : candidate,
          ),
        };
      });
      setMessage(`Marked ${basename(item.path)} as not worth`);
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy((current) => (current === busyKey ? null : current));
    }
  }

  async function markDetectedItemNotWorth(item) {
    if (!item?.path || !analysisResultRef.current?.by_source?.[item.path]) {
      return;
    }
    const busyKey = `mark-not-worth-${item.path}`;
    setBusy(busyKey);
    try {
      const result = await api("/analysis-decisions/not-worth", {
        method: "POST",
        body: {
          path: item.path,
          preset,
          encoder: ANALYSIS_ENCODER,
          reason: "Manually marked not worth",
        },
      });
      const decision = result.decision ?? {
        status: "not_worth",
        preset,
        encoder: ANALYSIS_ENCODER,
        reason: "Manually marked not worth",
      };
      const nextAnalysis = updateAnalysisResult(
        markAnalysisNotWorth(
          analysisResultRef.current,
          item.path,
          {
            reason: result.recommendation?.reason || decision.reason,
            encoder: result.recommendation?.recommended_encoder || ANALYSIS_ENCODER,
          },
        ),
      );
      const nextScan = updateScanResult((current) => {
        if (!current?.items) {
          return current;
        }
        return {
          ...current,
          items: current.items.map((candidate) =>
            candidate.path === item.path
              ? { ...candidate, analysis_decision: decision }
              : candidate,
          ),
        };
      });
      setAdvancedPreview((current) => {
        if (!current?.items) {
          return current;
        }
        return {
          ...current,
          items: current.items.map((candidate) =>
            candidate.path === item.path
              ? { ...candidate, analysis_decision: decision }
              : candidate,
          ),
        };
      });
      setSelectedAnalysisPaths((current) => {
        const next = new Set(current);
        next.delete(item.path);
        return next;
      });
      setPendingManualAnalysisPaths((current) => current.filter((path) => path !== item.path));
      if (nextScan && nextAnalysis && !planBlocked) {
        await buildPlan(nextScan, nextAnalysis);
      }
      setMessage(`Marked ${basename(item.path)} as not worth`);
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy((current) => (current === busyKey ? null : current));
    }
  }

  function cancelScan() {
    api("/scan/cancel", { method: "POST" }).catch(() => {});
    scanAbortRef.current?.abort();
    scanAbortRef.current = null;
    setBusy((current) => (current === "advanced-preview" ? null : current));
    setScanProgress(null);
    setMessage("Scan canceled");
  }

  async function analyzeDetected() {
    const currentConvertItems = detectedItems.filter((item) => item.action === "convert");
    if (!scanResult) {
      setMessage("Scan before analyzing");
      return;
    }
    if (queueRunning) {
      setMessage("Analysis and transcoding may both use the GPU and run slower");
    }
    try {
      const status = await api("/analysis/status");
      if (status?.running) {
        await restoreAnalysisStatus();
        return;
      }
    } catch (error) {
      setMessage(`Analysis status check failed: ${error.message}`);
    }
    let analysisBase = activeAnalysisResult;
    try {
      const cached = await restoreCachedAnalysis(scanResult);
      if (cached?.summary?.total) {
        analysisBase = mergeAnalysisResults(
          activeAnalysisResult,
          cached,
          currentConvertItems.map((item) => item.path),
          preset,
        );
        updateAnalysisResult(analysisBase);
      }
    } catch (error) {
      setMessage(`Analysis cache skipped: ${error.message}`);
    }
    const baseMatchesPreset = analysisBase?.preset === preset;
    const existingBySource = baseMatchesPreset ? analysisBase?.by_source ?? {} : {};
    const itemsToAnalyze = !baseMatchesPreset
      ? currentConvertItems
      : currentConvertItems.filter((item) => !existingBySource[item.path]);
    const analysisScan = scanResult
      ? {
          ...scanResult,
          items: itemsToAnalyze,
        }
      : null;
    const analysisCount = analysisScan?.items?.length ?? 0;
    if (!analysisScan) {
      setMessage("Scan before analyzing");
      return;
    }
    if (!analysisCount) {
      if (!planBlocked && analysisBase) {
        await buildPlan(scanResult, analysisBase);
      }
      setMessage("All queued files already have analysis");
      return;
    }
    setAnalysisRunning(true);
    setAnalysisPauseAfterCurrent(false);
    setAnalysisQueuePaused(false);
    analysisBatchPathsRef.current = new Set(itemsToAnalyze.map((item) => item.path));
    setAnalysisProgress(() =>
      Object.fromEntries(
        itemsToAnalyze.map((item, index) => [
          item.path,
          {
            done: 0,
            total: 0,
            qualityValue: null,
            fileIndex: index + 1,
            fileTotal: analysisCount,
            active: false,
          },
        ]),
      ),
    );
    setMessage("Analyzing samples");
    let keepAnalysisRunning = false;
    try {
      analysisStreamActiveRef.current = true;
      const result = await apiAnalyze(
        {
          scan_result: analysisScan,
          preset,
          encoder: ANALYSIS_ENCODER,
        },
        (event) => updateAnalysisProgress(event, setAnalysisProgress),
        (recommendation) => {
          applyStreamedAnalysisRecommendation(recommendation, {
            baseAnalysis: analysisBase,
            preserveManual: true,
          });
        },
      );
      const normalizedResult = normalizeAnalysisResult(result);
      const liveScan = scanResultRef.current;
      const convertPaths = (liveScan?.items ?? []).map((item) => item.path);
      // Merge against the live state, not the snapshot captured before streaming,
      // so a manual CQ pick made while analysis was still running is preserved.
      const mergedResult = updateAnalysisResult(
        analysisStale
          ? mergeAnalysisResults(null, normalizedResult, convertPaths, preset)
          : mergeAnalysisResults(
              analysisResultRef.current ?? analysisBase,
              normalizedResult,
              convertPaths,
              preset,
            ),
      );
      if (!planBlocked && liveScan) {
        await buildPlan(liveScan, mergedResult);
      }
      const summary = result.summary ?? {};
      const recommended = summary.recommended ?? 0;
      const notWorth = summary.not_worth ?? 0;
      const alreadyTried = summary.already_tried ?? 0;
      const error = summary.error ?? 0;
      const parts = [
        `${analysisCount} analyzed`,
        recommended ? `${recommended} recommended` : "",
        alreadyTried ? `${alreadyTried} already tried` : "",
        notWorth ? `${notWorth} not worth it` : "",
        error ? `${error} errors` : "",
      ].filter(Boolean);
      setMessage(`Analysis: ${parts.join(" · ")}`);
    } catch (error) {
      keepAnalysisRunning = await recoverAnalysisStream(error);
    } finally {
      analysisStreamActiveRef.current = false;
      if (!keepAnalysisRunning) {
        analysisBatchPathsRef.current = new Set();
        setAnalysisRunning(false);
        setAnalysisCanceling(false);
        setAnalysisPauseAfterCurrent(false);
        setAnalysisProgress((current) => {
          const stillActive = Object.values(current ?? {}).some((row) => row?.active);
          return stillActive ? current : {};
        });
      }
    }
  }

  async function runManualAnalysis(pathsToAnalyze, { label = "Analyzing", clearSelection = false } = {}) {
    if (!scanResult) {
      setMessage("Scan before analyzing");
      return;
    }
    const requested = new Set(pathsToAnalyze.filter(Boolean));
    const itemsToAnalyze = scanResult.items.filter(
      (candidate) => candidate.action === "convert" && requested.has(candidate.path),
    );
    if (!itemsToAnalyze.length) {
      setMessage("No transcode target selected");
      return;
    }
    unlockCompletedPaths(itemsToAnalyze.map((item) => item.path));
    if (analysisRunning || analysisStreamActiveRef.current) {
      queueManualAnalysis(itemsToAnalyze.map((item) => item.path));
      if (clearSelection) {
        setSelectedAnalysisPaths((existing) => {
          const next = new Set(existing);
          for (const item of itemsToAnalyze) {
            next.delete(item.path);
          }
          return next;
        });
      }
      setMessage(`Queued ${itemsToAnalyze.length === 1 ? basename(itemsToAnalyze[0].path) : `${itemsToAnalyze.length} files`} for analysis`);
      return;
    }
    try {
      const status = await api("/analysis/status");
      if (status?.running) {
        queueManualAnalysis(itemsToAnalyze.map((item) => item.path));
        await restoreAnalysisStatus();
        setMessage(`Queued ${itemsToAnalyze.length === 1 ? basename(itemsToAnalyze[0].path) : `${itemsToAnalyze.length} files`} for analysis`);
        if (clearSelection) {
          setSelectedAnalysisPaths((existing) => {
            const next = new Set(existing);
            for (const item of itemsToAnalyze) {
              next.delete(item.path);
            }
            return next;
          });
        }
        return;
      }
    } catch (error) {
      setMessage(`Analysis status check failed: ${error.message}`);
    }
    const analysisScan = { ...scanResult, items: itemsToAnalyze };
    const analysisCount = itemsToAnalyze.length;
    setPendingManualAnalysisPaths((existing) => existing.filter((path) => !requested.has(path)));
    setAnalysisRunning(true);
    setAnalysisPauseAfterCurrent(false);
    setAnalysisQueuePaused(false);
    analysisBatchPathsRef.current = new Set(itemsToAnalyze.map((item) => item.path));
    setAnalysisProgress(() =>
      Object.fromEntries(
        itemsToAnalyze.map((item, index) => [
          item.path,
          {
            done: 0,
            total: 0,
            qualityValue: null,
            fileIndex: index + 1,
            fileTotal: analysisCount,
            active: false,
          },
        ]),
      ),
    );
    setMessage(`${label} ${analysisCount === 1 ? basename(itemsToAnalyze[0].path) : `${analysisCount} files`}`);
    let keepAnalysisRunning = false;
    try {
      analysisStreamActiveRef.current = true;
      const result = await apiAnalyze(
        {
          scan_result: analysisScan,
          preset,
          encoder: ANALYSIS_ENCODER,
        },
        (event) => updateAnalysisProgress(event, setAnalysisProgress),
        (recommendation) => {
          applyStreamedAnalysisRecommendation(recommendation, {
            baseAnalysis: activeAnalysisResult,
            preserveManual: false,
          });
        },
      );
      const normalizedResult = normalizeAnalysisResult(result);
      const liveScan = scanResultRef.current;
      const detectedPaths = (liveScan?.items ?? []).map((candidate) => candidate.path);
      // Re-analysis is an explicit request to recompute, so fresh results replace any
      // prior manual pick for the analyzed files (preserveManual:false). Manual picks on
      // files outside this batch stay intact because they are absent from the fresh result.
      // Merge against live state so concurrent picks on other rows are not lost.
      const mergedResult = updateAnalysisResult(
        mergeAnalysisResults(
          analysisResultRef.current ?? activeAnalysisResult,
          normalizedResult,
          detectedPaths,
          preset,
          { preserveManual: false },
        ),
      );
      if (!planBlocked && liveScan) {
        await buildPlan(liveScan, mergedResult);
      }
      if (clearSelection) {
        setSelectedAnalysisPaths((existing) => {
          const next = new Set(existing);
          for (const item of itemsToAnalyze) {
            next.delete(item.path);
          }
          return next;
        });
      }
      setMessage(`${label.replace(/ing$/, "ed")} ${analysisCount === 1 ? basename(itemsToAnalyze[0].path) : `${analysisCount} files`}`);
    } catch (error) {
      keepAnalysisRunning = await recoverAnalysisStream(error);
    } finally {
      analysisStreamActiveRef.current = false;
      if (!keepAnalysisRunning) {
        analysisBatchPathsRef.current = new Set();
        setAnalysisRunning(false);
        setAnalysisCanceling(false);
        setAnalysisPauseAfterCurrent(false);
        setAnalysisProgress({});
      }
    }
  }

  async function reanalyzeItem(path) {
    await runManualAnalysis([path], { label: "Re-analyzing" });
  }

  async function reanalyzeSelected() {
    await runManualAnalysis([...selectedAnalysisPaths], {
      label: "Re-analyzing",
      clearSelection: true,
    });
  }

  async function reanalyzeAllDetected() {
    const pathsToAnalyze = detectedItems
      .filter((item) => item.action === "convert")
      .map((item) => item.path);
    await runManualAnalysis(pathsToAnalyze, { label: "Re-analyzing" });
  }

  async function restoreAnalysisStatus() {
    const status = await api("/analysis/status");
    const progress = status?.progress && typeof status.progress === "object" ? status.progress : {};
    if (status?.running) {
      setAnalysisRunning(true);
      setAnalysisCanceling(Boolean(status?.canceling));
      setAnalysisPauseAfterCurrent(Boolean(status?.pause_after_current));
      setAnalysisProgress(progress);
      setMessage(
        status?.canceling
          ? "Canceling analysis"
          : status?.pause_after_current
            ? "Pausing analysis after current file"
            : analysisStatusFromProgress(progress) || "Analysis is running",
      );
    }
    if (status?.result) {
      const incoming = normalizeAnalysisResult(status.result);
      const incomingPaths = Object.keys(incoming.by_source ?? {});
      const liveScan = scanResultRef.current;
      const sourcePaths = (liveScan?.items ?? []).map((item) => item.path);
      // Keep preserveManual true here: status polls must not yank a CQ the
      // user just selected while bulk analysis is still running.
      // Explicit re-analyze uses preserveManual:false on its own merge path.
      const mergedResult = updateAnalysisResult(
        mergeAnalysisResults(analysisResultRef.current, incoming, sourcePaths, incoming.preset),
      );
      if (incomingPaths.length) {
        setPendingManualAnalysisPaths((existing) =>
          existing.filter((path) => !incomingPaths.includes(path)),
        );
      }
      if (!status.running) {
        setAnalysisProgress({});
        setAnalysisRunning(false);
        setAnalysisCanceling(false);
        setAnalysisPauseAfterCurrent(false);
        setAnalysisQueuePaused(Boolean(status.paused));
      }
      if (liveScan && !planBlocked && !status.running) {
        await buildPlan(liveScan, mergedResult);
      }
    }
    if (!status?.running && !status?.result) {
      setAnalysisRunning(false);
      setAnalysisCanceling(false);
      setAnalysisPauseAfterCurrent(false);
      setAnalysisQueuePaused(Boolean(status?.paused));
      setAnalysisProgress({});
    }
    return status;
  }

  async function recoverAnalysisStream(error) {
    try {
      const status = await restoreAnalysisStatus();
      if (status?.running) {
        setMessage("Analysis is still running");
        return true;
      }
    } catch {
      // Fall through to the original stream error.
    }
    setMessage(error.message);
    return false;
  }

  async function pauseAnalysisAfterCurrent() {
    if (!analysisRunning || analysisCanceling || analysisPauseAfterCurrent) {
      return;
    }
    setAnalysisPauseAfterCurrent(true);
    setAnalysisQueuePaused(true);
    setMessage("Will pause analysis after current file");
    try {
      const result = await api("/analysis/pause-after-current", { method: "POST" });
      if (!result.pause_requested) {
        setAnalysisPauseAfterCurrent(false);
        setAnalysisQueuePaused(false);
        setMessage("Analysis is not running");
      }
    } catch (error) {
      setAnalysisPauseAfterCurrent(false);
      setAnalysisQueuePaused(false);
      setMessage(`Pause analysis failed: ${error.message}`);
    }
  }

  async function resumeAnalysisQueue() {
    if (analysisRunning && analysisPauseAfterCurrent) {
      setAnalysisPauseAfterCurrent(false);
      setAnalysisQueuePaused(false);
      setMessage("Analysis will keep going");
      try {
        const result = await api("/analysis/resume", { method: "POST" });
        if (!result.resume_requested) {
          setMessage("Analysis is not running");
        }
      } catch (error) {
        setAnalysisPauseAfterCurrent(true);
        setAnalysisQueuePaused(true);
        setMessage(`Resume analysis failed: ${error.message}`);
      }
      return;
    }
    if (!pendingManualAnalysisPaths.length) {
      setAnalysisQueuePaused(false);
      return;
    }
    setAnalysisQueuePaused(false);
    setMessage(
      `Resuming analysis queue (${pendingManualAnalysisPaths.length})`,
    );
  }

  async function cancelAnalysis() {
    if (!analysisRunning) {
      return;
    }
    setAnalysisCanceling(true);
    setAnalysisPauseAfterCurrent(false);
    setAnalysisQueuePaused(false);
    setPendingManualAnalysisPaths([]);
    setMessage("Canceling analysis");
    try {
      const result = await api("/analysis/cancel", { method: "POST" });
      if (!result.cancel_requested) {
        setAnalysisRunning(false);
        setAnalysisCanceling(false);
        setAnalysisPauseAfterCurrent(false);
        setAnalysisProgress({});
        setMessage("Analysis is not running");
      }
    } catch (error) {
      setAnalysisCanceling(false);
      setMessage(
        /404|not found/i.test(error.message)
          ? "Cancel analysis needs a backend restart"
          : `Cancel analysis failed: ${error.message}`,
      );
    }
  }

  function applyStreamedAnalysisRecommendation(
    recommendation,
    { baseAnalysis = activeAnalysisResult, preserveManual = true } = {},
  ) {
    const liveScan = scanResultRef.current;
    const livePaths = new Set((liveScan?.items ?? []).map((item) => item.path));
    if (!recommendation?.source_path || !livePaths.has(recommendation.source_path)) {
      return;
    }
    const mergedResult = mergeStreamedRecommendation(
      analysisResultRef.current ?? baseAnalysis,
      recommendation,
      preset,
      { preserveManual },
    );
    updateAnalysisResult(mergedResult);
    if (recommendation?.source_path) {
      setPendingManualAnalysisPaths((existing) =>
        existing.filter((path) => path !== recommendation.source_path),
      );
    }
    if (!planBlocked && liveScan) {
      buildPlan(liveScan, mergedResult).catch((error) => setMessage(error.message));
    }
  }

  async function buildPlan(
    scanPayload = scanResult,
    analysisPayload = activeAnalysisResult,
    { updateState = true } = {},
  ) {
    if (!scanPayload) {
      return null;
    }
    const requestSeq = updateState ? planRequestSeqRef.current + 1 : planRequestSeqRef.current;
    if (updateState) {
      planRequestSeqRef.current = requestSeq;
    }
    const analysisCountAtRequest = analysisRecommendationCount(analysisPayload);
    if (selectedSettings.output_mode === "output_folder" && !selectedSettings.output_root) {
      if (updateState) {
        setPlanResult(null);
      }
      throw new Error("Choose an output folder");
    }
    const result = await api("/plan", {
      method: "POST",
      body: {
        scan_result: scanPayload,
        settings: {
          ...selectedSettings,
          analysis_recommendations: analysisPayload?.by_source ?? {},
        },
      },
    });
    if (!updateState) {
      return result;
    }
    if (requestSeq !== planRequestSeqRef.current) {
      return result;
    }
    if (analysisRecommendationCount(analysisResultRef.current) > analysisCountAtRequest) {
      return result;
    }
    setPlanResult(result);
    if (result.warnings?.length) {
      setMessage(result.warnings[0]);
    }
    return result;
  }

  function scanResultForSources(sourcePaths) {
    if (!scanResult || !sourcePaths?.length) {
      return scanResult;
    }
    const wanted = new Set(sourcePaths);
    return {
      ...scanResult,
      items: (scanResult.items ?? []).filter((item) => wanted.has(item.path)),
    };
  }

  async function restoreCachedAnalysis(scanPayload = scanResult) {
    if (!scanPayload) {
      return null;
    }
    const result = await api("/analysis-cache/restore", {
      method: "POST",
      body: {
        scan_result: scanPayload,
        preset,
        encoder: ANALYSIS_ENCODER,
      },
    });
    return normalizeAnalysisResult(result);
  }

  async function restoreAndApplyCachedAnalysis(scanPayload = scanResult, baseAnalysis = activeAnalysisResult) {
    if (!scanPayload) {
      return null;
    }
    const cached = await restoreCachedAnalysis(scanPayload);
    if (!hasAnalysisRows(cached)) {
      return null;
    }
    const sourcePaths = (scanPayload.items ?? [])
      .filter((item) => item.action === "convert")
      .map((item) => item.path);
    const merged = mergeAnalysisResults(baseAnalysis, cached, sourcePaths, preset);
    updateAnalysisResult(merged);
    if (!planBlocked) {
      await buildPlan(scanPayload, merged);
    }
    return merged;
  }

  async function startJobs({ sourcePath = null, all = false, selected = false } = {}) {
    if (planBlocked) {
      setMessage("Choose an output folder first");
      return;
    }
    if (analysisStale) {
      setMessage(`Re-analyze for ${formatPresetLabel(preset)} before starting`);
      return;
    }
    setBusy("run");
    try {
      const sourcePaths = sourcePath
        ? [sourcePath]
        : selected
          ? [...selectedAnalysisPaths]
          : null;
      // Reuse the in-memory plan when it already has the requested jobs so Start
      // does not wait on a second /plan + registry rebuild before append — but only
      // when each job still matches the live analysis CQ/encoder. After re-analyze,
      // a stale plan would encode the old CQ while the table shows the new one.
      const liveAnalysis = analysisResultRef.current ?? activeAnalysisResult;
      let plan = null;
      if (
        sourcePath
        && planResult?.jobs?.some((job) => job.source_path === sourcePath)
        && planJobsMatchAnalysis(
          planResult.jobs.filter((job) => job.source_path === sourcePath),
          liveAnalysis,
        )
      ) {
        plan = {
          ...planResult,
          jobs: planResult.jobs.filter((job) => job.source_path === sourcePath),
        };
      } else if (
        selected
        && planResult?.jobs?.length
        && [...selectedAnalysisPaths].every((path) =>
          (planResult.jobs ?? []).some((job) => job.source_path === path),
        )
        && planJobsMatchAnalysis(
          planResult.jobs.filter((job) => selectedAnalysisPaths.has(job.source_path)),
          liveAnalysis,
        )
      ) {
        const wanted = selectedAnalysisPaths;
        plan = {
          ...planResult,
          jobs: planResult.jobs.filter((job) => wanted.has(job.source_path)),
        };
      } else {
        plan = await buildPlan(
          sourcePaths?.length ? scanResultForSources(sourcePaths) : scanResult,
          liveAnalysis,
          { updateState: !sourcePaths?.length },
        );
      }
      if (!plan?.jobs?.length) {
        setMessage("No transcode jobs to run");
        return;
      }
      let jobs = plan.jobs;
      if (sourcePath) {
        jobs = jobs.filter((job) => job.source_path === sourcePath);
      } else if (selected) {
        jobs = jobs.filter((job) => selectedAnalysisPaths.has(job.source_path));
      } else if (all) {
        jobs = jobs;
      }
      if (queueRunning && currentRun) {
        const alreadyInActiveQueue = new Set((currentRun.jobs ?? []).map((job) => job.source_path));
        const blockedByCurrentRun = jobs.filter((job) => alreadyInActiveQueue.has(job.source_path));
        jobs = jobs.filter((job) => !alreadyInActiveQueue.has(job.source_path));
        if (!jobs.length && sourcePath && blockedByCurrentRun.length) {
          setMessage("That file is already in the current queue; run it again after the queue ends");
          return;
        }
      }
      if (!jobs.length) {
        setMessage(sourcePath ? "No Job Found for That File" : "No new jobs to add");
        return;
      }
      unlockCompletedPaths(jobs.map((job) => job.source_path));
      const appendToRun = queueRunning && currentRun;
      setMessage(
        jobs.length === 1
          ? `${appendToRun ? "Adding" : "Starting"} ${basename(jobs[0].source_path)}`
          : `${appendToRun ? "Adding" : "Starting"} ${jobs.length} files`,
      );
      runMutationSeqRef.current += 1;
      const run = await api(appendToRun ? `/run/${currentRun.id}/append` : "/run", {
        method: "POST",
        body: {
          plan_result: { ...plan, jobs },
          encoder: ANALYSIS_ENCODER,
        },
      });
      setCurrentRun(run);
      setMessage(appendToRun ? "Added to current queue" : jobs.length === 1 ? "Transcode running" : "Queue running");
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy(null);
    }
  }

  async function controlRun(action) {
    if (!currentRun) {
      return;
    }
    const busyKey = `run-control-${action}`;
    setBusy(busyKey);
    try {
      runMutationSeqRef.current += 1;
      const response = await api(`/run/${currentRun.id}/${action}`, { method: "POST" });
      const run = response?.id ? response : await api(`/run/${currentRun.id}`);
      setCurrentRun(isWorkerManagedActiveRun(run) ? run : null);
      if (!isActiveRunStatus(run.status)) {
        await refreshHistory();
      }
      setMessage(runControlMessage(action, run.status));
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy((current) => (current === busyKey ? null : current));
    }
  }

  async function refreshHistory({ all = false } = {}) {
    const query = all ? "/history?all_runs=true" : "/history?limit=40";
    const result = await api(query);
    setHistoryRuns(result.runs ?? []);
    if (result.meta?.warning) {
      setMessage(result.meta.warning);
    }
    return result;
  }

  async function clearHistory() {
    if (!historyRuns.length) {
      return;
    }
    const okay = window.confirm(
      "Clear all saved history entries? This keeps current queue state but removes completed history from the app.",
    );
    if (!okay) {
      return;
    }
    setBusy("clear-history");
    try {
      const result = await api("/history/clear", { method: "POST" });
      setHistoryRuns(result.runs ?? []);
      setCompletedPaths(new Set());
      const nextAnalysis = removeAlreadyTriedAnalysis(activeAnalysisResult);
      updateAnalysisResult(nextAnalysis);
      if (scanResult && !planBlocked) {
        await buildPlan(scanResult, nextAnalysis);
      }
      setMessage("History Cleared");
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy((current) => (current === "clear-history" ? null : current));
    }
  }

  async function removeHistoryItem(job) {
    const busyKey = historyBusyKey("remove-history", job);
    setBusy(busyKey);
    try {
      const result = await api("/history/remove", {
        method: "POST",
        body: historyJobIdentity(job),
      });
      setHistoryRuns(result.runs ?? []);
      unlockCompletedPaths([job.source_path]);
      const nextAnalysis = removeAlreadyTriedAnalysis(activeAnalysisResult, job.source_path);
      updateAnalysisResult(nextAnalysis);
      if (scanResult && !planBlocked) {
        await buildPlan(scanResult, nextAnalysis);
      }
      setMessage("History Entry Removed");
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy((current) => (current === busyKey ? null : current));
    }
  }

  async function cleanupJob(job) {
    if (cleanupActionForJob(job) !== "replace") {
      setMessage("Cleanup is not available for this history entry");
      return;
    }
    const okay = window.confirm(
      `Replace the original with the validated transcode output?\n\n${basename(job.source_path)}`,
    );
    if (!okay) {
      return;
    }
    const busyKey = historyBusyKey("cleanup", job);
    setBusy(busyKey);
    try {
      const result = await api("/cleanup", {
        method: "POST",
        body: historyJobIdentity(job),
      });
      setMessage(result.reason);
      applyCleanupResultToHistory(result);
      await refreshHistory();
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy((current) => (current === busyKey ? null : current));
    }
  }

  async function deleteOutputJob(job) {
    if (!deleteOutputAvailableForJob(job)) {
      setMessage("Delete output is not available for this history entry");
      return;
    }
    const busyKey = historyBusyKey("delete-output", job);
    setBusy(busyKey);
    try {
      const result = await api("/cleanup/delete-output", {
        method: "POST",
        body: historyJobIdentity(job),
      });
      setMessage(result.reason);
      applyCleanupResultToHistory(result);
      await refreshHistory();
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy((current) => (current === busyKey ? null : current));
    }
  }

  function applyCleanupResultToHistory(result) {
    if (!result?.run_id || !result?.job_id) {
      return;
    }
    setHistoryRuns((runs) => applyCleanupResultToRuns(runs, result));
  }

  async function openPath(action, path) {
    if (isRemoteBrowser()) {
      if (action === "open_file") {
        const url = browserMediaUrl(path);
        setMessage(`Opening file in this browser: ${basename(path || "")}`);
        window.open(url, "_blank", "noopener");
        return true;
      }
      setMessage("Folder open only works on the machine running the app");
      return false;
    }
    setMessage(openActionMessage(action, path, "opening"));
    try {
      await api("/open", { method: "POST", body: { action, path } });
      setMessage(openActionMessage(action, path, "opened"));
      return true;
    } catch (error) {
      setMessage(error.message);
      return false;
    }
  }

  function openComparePreview(sourcePath, candidate) {
    const qualityValue = Number(candidate?.quality_value);
    const encoder = candidate?.encoder || ANALYSIS_ENCODER;
    if (!sourcePath || Number.isNaN(qualityValue)) {
      setMessage("Choose an analyzed CQ result first");
      return;
    }
    setCompareDialog({
      sourcePath,
      candidate: { ...candidate, encoder },
      mode: COMPARE_MODE_AB_LOOP,
      timestamp: "",
      duration: "30",
      previewResult: null,
      activePreviewIndex: 0,
      revealVisibleByWindow: {},
    });
    setCompareDialogStatus(null);
  }

  function updateCompareDialog(patch) {
    setCompareDialog((existing) => (existing ? { ...existing, ...patch } : existing));
    setCompareDialogStatus(null);
  }

  async function buildComparePreviewFromDialog(event) {
    event?.preventDefault();
    const dialog = compareDialog;
    const qualityValue = Number(dialog?.candidate?.quality_value);
    const encoder = dialog?.candidate?.encoder || ANALYSIS_ENCODER;
    const sourcePath = dialog?.sourcePath;
    const key = dialog ? comparePreviewButtonKey(sourcePath, dialog.candidate) : null;
    const mode = dialog?.mode || COMPARE_MODE_AB_LOOP;
    const sideBySide = mode === COMPARE_MODE_SIDE_BY_SIDE;
    if (!dialog || !sourcePath || Number.isNaN(qualityValue)) {
      setMessage("Choose an analyzed CQ result first");
      return;
    }
    const parsed = sideBySide ? parseCompareWindowInput(dialog.timestamp, dialog.duration) : null;
    if (parsed?.error) {
      setCompareDialogStatus({ tone: "error", text: parsed.error });
      setMessage(`Compare failed: ${parsed.error}`);
      return;
    }
    if (comparePreviewKey) {
      setCompareDialogStatus({ tone: "busy", text: "Already building a compare preview." });
      setMessage("Already building a compare preview");
      return;
    }
    setComparePreviewKey(key);
    const label = sideBySide ? parsed.label : "analysis windows";
    setCompareDialogStatus({
      tone: "busy",
      text: analysisRunning
        ? `Building ${label} for CQ ${qualityValue} while analysis continues. Both may run slower.`
        : `Building ${label} for CQ ${qualityValue}. This can take a bit.`,
    });
    setMessage(`Building ${sideBySide ? "side-by-side sample" : "A/B loop"} for CQ ${qualityValue}`);
    try {
      const body = {
        source_path: sourcePath,
        quality_value: qualityValue,
        encoder,
        mode,
      };
      if (sideBySide) {
        body.window = parsed.window;
      }
      const result = await api("/analysis/compare-preview", {
        method: "POST",
        body,
      });
      const previews = Array.isArray(result?.previews) ? result.previews : [];
      setCompareDialog((existing) => (
        existing
          ? {
            ...existing,
            previewResult: result,
            activePreviewIndex: 0,
            revealVisibleByWindow: {},
          }
          : existing
      ));
      setCompareDialogStatus({
        tone: "good",
        text: previews.length > 1
          ? `${result.reused ? "Loaded cached" : "Built"} ${previews.length} compare windows for CQ ${qualityValue}`
          : `${result.reused ? "Loaded cached" : "Built"} compare preview for CQ ${qualityValue}`,
      });
      setMessage(
        result.reused
          ? `Loaded cached comparison for CQ ${qualityValue}`
          : `Built comparison for CQ ${qualityValue}`,
      );
    } catch (error) {
      setCompareDialogStatus({ tone: "error", text: error.message });
      setMessage(`Compare failed: ${error.message}`);
    } finally {
      setComparePreviewKey(null);
    }
  }

  return (
    <main className="app-shell">
      <header className="tool-header">
        <div className="tool-header-row">
          <h1>Media Transcode</h1>
        </div>
        <StatusStrip
          message={message}
          analysisRunning={analysisRunning}
          analysisCanceling={analysisCanceling}
          cancelAnalysis={cancelAnalysis}
          scanRunning={busy === "advanced-preview"}
          cancelScan={cancelScan}
        />
        <ScanProgressBar progress={scanProgress} />
      </header>

      <section className="workspace">
        <div className="primary-column advanced-mode">
          <AdvancedInputPanel
            folder={advancedFolder}
            setFolder={(value) => {
              setAdvancedFolder(value);
              setAdvancedPreview(null);
              setAdvancedPreviewStale(false);
            }}
            includeSubfolders={advancedIncludeSubfolders}
            setIncludeSubfolders={setAdvancedIncludeSubfolders}
            maxSizeGb={advancedMaxSizeGb}
            setMaxSizeGb={setAdvancedMaxSizeGb}
            minSizeGb={advancedMinSizeGb}
            setMinSizeGb={setAdvancedMinSizeGb}
            minSizePerMinute={advancedMinSizePerMinute}
            setMinSizePerMinute={setAdvancedMinSizePerMinute}
            resolutionBuckets={advancedResolutionBuckets}
            setResolutionBuckets={setAdvancedResolutionBuckets}
            extensions={advancedExtensions}
            setExtensions={setAdvancedExtensions}
            skipHevc={advancedSkipHevc}
            setSkipHevc={setAdvancedSkipHevc}
            skipAv1={advancedSkipAv1}
            setSkipAv1={setAdvancedSkipAv1}
            hideNotWorth={advancedHideNotWorth}
            setHideNotWorth={setAdvancedHideNotWorth}
            preview={advancedPreview}
            previewState={advancedDisplayState}
            pickFolder={() => pickFolder()}
            previewScan={previewAdvancedScan}
            applySelection={applyAdvancedSelection}
            busy={busy}
            previewStale={advancedPreviewStale}
            onScanOptionChange={() => {
              if (advancedPreview) {
                setAdvancedPreviewStale(true);
              }
            }}
          />
          <AdvancedPreviewPanel
            preview={advancedPreview}
            previewState={advancedDisplayState}
            queuedPaths={queuedPaths}
            addItem={(item) => addAdvancedItemsToQueue([item])}
            markNotWorth={markPreviewItemNotWorth}
            openPath={openPath}
            busy={busy}
          />
          <ConfigToolbar
            outputDestination={outputDestination}
            setOutputDestination={setOutputDestination}
            outputRoot={outputRoot}
            setOutputRoot={setOutputRoot}
            pickOutputFolder={() => pickFolder({ forOutput: true })}
          />

          <section className="panel detected-panel" aria-labelledby="detected-title">
            <PanelHeader
              icon={ListChecks}
              title="Detected for Transcode"
              meta={`${convertCount} To Transcode · ${skipCount} Skipped · ${errorCount} Errors`}
            />
            <ScanTable
              items={detectedItems}
              sessionReady={sessionReady}
              listResetKey={scanResult?.created_at ?? ""}
              plan={planResult}
              outputNames={outputNames}
              setOutputName={setOutputName}
              removeInput={removeInput}
              openPath={openPath}
              currentRun={currentRun}
              analysisResult={analysisResult}
              analysisStale={analysisStale}
              analysisProgress={analysisProgress}
              analysisRunning={analysisRunning}
              selectAnalysisCq={selectAnalysisCq}
              openComparePreview={openComparePreview}
              comparePreviewKey={comparePreviewKey}
              manualCqInputs={manualCqInputs}
              manualCqBusyKey={manualCqBusyKey}
              setManualCqInput={setManualCqInput}
              analyzeManualCq={analyzeManualCq}
              useManualCq={useManualCq}
              reanalyzeItem={reanalyzeItem}
              markItemNotWorth={markDetectedItemNotWorth}
              selectedAnalysisPaths={selectedAnalysisPaths}
              toggleAnalysisSelection={toggleAnalysisSelection}
              setAllAnalysisSelection={setAllAnalysisSelection}
              pendingManualAnalysisSet={pendingManualAnalysisSet}
              completedPaths={completedPaths}
              planBlocked={planBlocked}
              queueRunning={queueRunning}
              busy={busy}
              startJob={(sourcePath) => startJobs({ sourcePath })}
            />
            <DetectedActions
              itemCount={detectedItems.length}
              convertCount={convertCount}
              jobCount={jobCount}
              pendingJobCount={pendingJobCount}
              planBlocked={planBlocked}
              planImpactLabel={planImpactLabel}
              running={queueRunning}
              busy={busy}
              analyzeDetected={analyzeDetected}
              reanalyzeSelected={reanalyzeSelected}
              reanalyzeAllDetected={reanalyzeAllDetected}
              startAll={() => startJobs({ all: true })}
              startSelected={() => startJobs({ selected: true })}
              clearDetected={clearDetectedList}
              selectedAnalysisCount={selectedAnalysisCount}
              selectedStartCount={selectedStartCount}
              pendingManualAnalysisCount={pendingManualAnalysisPaths.length}
              analysisResult={analysisResult}
              analysisStale={analysisStale}
              preset={preset}
              analysisProgress={analysisProgress}
              analysisRunning={analysisRunning}
              analysisCanceling={analysisCanceling}
              analysisPauseAfterCurrent={analysisPauseAfterCurrent}
              analysisQueuePaused={analysisQueuePaused}
              pauseAnalysisAfterCurrent={pauseAnalysisAfterCurrent}
              resumeAnalysisQueue={resumeAnalysisQueue}
              cancelAnalysis={cancelAnalysis}
            />
          </section>

          <section className="panel post-run-panel">
            <QueuePanel
              run={currentRun}
              controlRun={controlRun}
              removeQueuedJob={removeQueuedJob}
              busy={busy}
            />
            <ActivityPanel
              runs={historyRuns}
              onShowAllHistory={() => refreshHistory({ all: true }).catch((error) => setMessage(error.message))}
              autoReplaceHistory={autoReplaceHistory}
              setAutoReplaceHistory={setAutoReplaceHistory}
              cleanupJob={cleanupJob}
              deleteOutputJob={deleteOutputJob}
              removeHistoryItem={removeHistoryItem}
              clearHistory={clearHistory}
              busy={busy}
              openPath={openPath}
            />
          </section>
        </div>
      </section>
      {compareDialog ? (
        <ComparePreviewDialog
          dialog={compareDialog}
          busy={comparePreviewKey === comparePreviewButtonKey(compareDialog.sourcePath, compareDialog.candidate)}
          status={compareDialogStatus}
          mediaUrlForPath={browserMediaUrl}
          onChange={updateCompareDialog}
          onClose={() => {
            setCompareDialog(null);
            setCompareDialogStatus(null);
          }}
          onSubmit={buildComparePreviewFromDialog}
        />
      ) : null}
    </main>
  );
}

function openActionMessage(action, path, state) {
  const name = basename(path || "");
  const label = action === "open_folder" || action === "reveal_output" ? "folder" : "file";
  if (state === "opening") {
    return `Opening ${label}${name ? `: ${name}` : ""}`;
  }
  return `Opened ${label}${name ? `: ${name}` : ""}`;
}

function isRemoteBrowser() {
  const host = window.location.hostname;
  return Boolean(host && host !== "127.0.0.1" && host !== "localhost" && host !== "::1");
}

function browserMediaUrl(path) {
  return `/media-file?path=${encodeURIComponent(path || "")}`;
}

const rootElement = document.getElementById("root");
const root = rootElement.__mediaTranscodeRoot || createRoot(rootElement);
rootElement.__mediaTranscodeRoot = root;
root.render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
