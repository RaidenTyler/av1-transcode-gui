import {
  basename,
  formatBytes,
  resolveOutputDisplayName,
} from "./mediaFormat.js";
import {
  AnalysisBadge,
  formatScanItemStatus,
} from "./analysisComponents.jsx";
import {
  ItemRunControl,
  getItemRunState,
} from "./queuePanels.jsx";
import {
  RowActions,
  TableListFooter,
  useLimitedList,
} from "./uiComponents.jsx";

export function ScanTable({
  items,
  sessionReady,
  listResetKey,
  plan,
  analysisResult,
  outputNames,
  setOutputName,
  removeInput,
  openPath,
  currentRun,
  completedPaths,
  planBlocked,
  queueRunning,
  busy,
  startJob,
  analysisStale,
  analysisProgress,
  analysisRunning,
  selectAnalysisCq,
  openComparePreview,
  comparePreviewKey,
  manualCqInputs,
  manualCqBusyKey,
  setManualCqInput,
  analyzeManualCq,
  useManualCq,
  reanalyzeItem,
  markItemNotWorth,
  selectedAnalysisPaths,
  toggleAnalysisSelection,
  setAllAnalysisSelection,
  pendingManualAnalysisSet,
}) {
  const jobsBySource = new Map((plan?.jobs ?? []).map((job) => [job.source_path, job]));
  const analysisBySource = analysisResult?.by_source ?? {};
  const { visibleItems, showAll, setShowAll, needsLimit, total, limit } = useLimitedList(
    items,
    listResetKey,
  );

  if (!items.length) {
    return <div className="empty-list">{sessionReady ? "Add paths and scan." : "Loading workspace..."}</div>;
  }
  const visibleConvertPaths = visibleItems
    .filter((item) => item.action === "convert")
    .map((item) => item.path);
  const visibleSelectedCount = visibleConvertPaths.filter((path) => selectedAnalysisPaths.has(path)).length;
  const allVisibleSelected = Boolean(visibleConvertPaths.length && visibleSelectedCount === visibleConvertPaths.length);

  return (
    <>
      <div className="table-wrap detected-table-wrap">
        <table className="detected-table">
          <colgroup>
            <col className="detected-select-col" />
            <col className="detected-file-col" />
            <col className="detected-analysis-col" />
            <col className="detected-workflow-col" />
          </colgroup>
          <thead>
            <tr>
              <th className="select-head">
                <input
                  type="checkbox"
                  checked={allVisibleSelected}
                  onChange={(event) => setAllAnalysisSelection(visibleConvertPaths, event.target.checked)}
                  disabled={!visibleConvertPaths.length || busy === "run"}
                  aria-label="Select visible files for manual analysis"
                />
              </th>
              <th>Source</th>
              <th>Quality decision</th>
              <th>Output &amp; actions</th>
            </tr>
          </thead>
          <tbody>
            {visibleItems.map((item) => {
              const job = jobsBySource.get(item.path);
              const runState = getItemRunState(item.path, currentRun, completedPaths);
              const itemProgress = analysisProgress[item.path];
              const recommendation = analysisBySource[item.path];
              const itemAnalyzing = analysisRunning && Boolean(itemProgress) && !itemProgress?.complete;
              const queuedForAnalysis =
                pendingManualAnalysisSet.has(item.path) && !recommendation && !itemProgress?.complete;
              return (
                <tr key={item.path}>
                  <td className="select-cell">
                    {item.action === "convert" ? (
                      <input
                        type="checkbox"
                        checked={selectedAnalysisPaths.has(item.path)}
                        onChange={() => toggleAnalysisSelection(item.path)}
                        disabled={busy === "run"}
                        aria-label={`Select ${basename(item.path)} for manual analysis`}
                      />
                    ) : null}
                  </td>
                  <td className="file-cell">
                    <button
                      className="file-open-link"
                      type="button"
                      onClick={() => openPath("open_file", item.path)}
                      title={item.path}
                    >
                      {basename(item.path)}
                    </button>
                    {item.action === "convert" ? (
                      <span className="file-detail">
                        {formatBytes(item.size_bytes)} · {item.resolution} · {item.codec_label ?? "Unknown"}
                      </span>
                    ) : (
                      <span className="file-detail status-note">{formatScanItemStatus(item)}</span>
                    )}
                  </td>
                  <td className="analysis-cell">
                    <AnalysisBadge
                      item={item}
                      recommendation={recommendation}
                      analyzing={itemAnalyzing}
                      progress={itemProgress}
                      queued={queuedForAnalysis}
                      stale={analysisStale}
                      onSelectCq={(qualityValue, encoder) => selectAnalysisCq(item.path, qualityValue, encoder)}
                      onCompareCq={(candidate) => openComparePreview(item.path, candidate)}
                      comparePreviewKey={comparePreviewKey}
                      manualCqValue={manualCqInputs[item.path] ?? ""}
                      manualCqBusy={manualCqBusyKey === item.path}
                      onManualCqChange={(value) => setManualCqInput(item.path, value)}
                      onManualCqAnalyze={() => analyzeManualCq(item.path)}
                      onManualCqUse={() => useManualCq(item.path)}
                      onReanalyze={() => reanalyzeItem(item.path)}
                      onMarkNotWorth={() => markItemNotWorth(item)}
                      notWorthBusy={busy === `mark-not-worth-${item.path}`}
                      notWorthDisabled={runState === "running" || runState === "waiting"}
                    />
                  </td>
                  <td className="detected-workflow-cell">
                    {item.action === "convert" ? (
                      <>
                        <input
                          type="text"
                          value={resolveOutputDisplayName(item.path, job, outputNames, recommendation)}
                          onChange={(event) => setOutputName(item.path, event.target.value)}
                          aria-label={`Output name for ${basename(item.path)}`}
                        />
                        <div className="detected-workflow-actions">
                          {job ? (
                            <ItemRunControl
                              runState={runState}
                              disabled={
                                planBlocked
                                || analysisStale
                                || busy === "run"
                                || runState === "running"
                                || runState === "waiting"
                              }
                              onStart={() => startJob(item.path)}
                              label={basename(item.path)}
                            />
                          ) : null}
                          <RowActions
                            open={() => openPath("open_file", item.path)}
                            folder={() => openPath("open_folder", item.path)}
                            remove={() => removeInput(item.path)}
                          />
                        </div>
                      </>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <TableListFooter
        total={total}
        limit={limit}
        showAll={showAll}
        needsLimit={needsLimit}
        onShowAll={() => setShowAll(true)}
        onShowFewer={() => setShowAll(false)}
      />
    </>
  );
}
