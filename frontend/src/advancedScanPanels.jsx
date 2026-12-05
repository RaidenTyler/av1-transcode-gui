import { useEffect, useMemo, useState } from "react";
import {
  Check,
  ClipboardCopy,
  FilePlus2,
  FolderOpen,
  LoaderCircle,
  Search,
  SlidersHorizontal,
  XCircle,
} from "lucide-react";
import {
  PanelHeader,
  RadioLabel,
} from "./uiComponents.jsx";
import {
  EXTENSION_FILTER_OPTIONS,
  RESOLUTION_FILTER_OPTIONS,
  normalizeAdvancedSortPreference,
  notWorthAnalysisDecision,
  sortAdvancedPreviewItems,
} from "./workflowLogic.js";
import {
  basename,
  formatBytes,
  formatDurationSeconds,
  formatSimpleCodec,
  formatSizePerMinute,
  sourceSearchText,
} from "./mediaFormat.js";
import { analysisDecisionTitle } from "./analysisComponents.jsx";

const ADVANCED_SORT_OPTIONS = [
  ["filename", "Filename"],
  ["size", "Size"],
  ["mb_min", "MB/min"],
  ["duration", "Duration"],
  ["resolution", "Resolution"],
  ["codec", "Codec"],
];
const ADVANCED_SORT_STORAGE_KEY = "media-transcode-gui:advanced-preview-sort";

export function ConfigToolbar({
  outputDestination,
  setOutputDestination,
  outputRoot,
  setOutputRoot,
  pickOutputFolder,
}) {
  return (
    <section className="config-toolbar" aria-label="Settings">
      <div className="config-toolbar-group config-toolbar-output">
        <span className="config-toolbar-label" id="output-title">
          Output
        </span>
        <div className="output-options-inline">
          <RadioLabel
            name="output-destination"
            checked={outputDestination === "beside_original"}
            title="Beside original"
            onChange={() => setOutputDestination("beside_original")}
          />
          <RadioLabel
            name="output-destination"
            checked={outputDestination === "output_folder"}
            title="Output folder"
            onChange={() => setOutputDestination("output_folder")}
          />
          {outputDestination === "output_folder" ? (
            <div className="output-root-row">
              <input
                className="path-input"
                type="text"
                value={outputRoot}
                onChange={(event) => setOutputRoot(event.target.value)}
                placeholder="Output folder path"
                title={outputRoot}
              />
              <button className="ghost-action" type="button" onClick={pickOutputFolder}>
                Pick
              </button>
            </div>
          ) : null}
        </div>
      </div>
    </section>
  );
}

export function AdvancedInputPanel({
  folder,
  setFolder,
  includeSubfolders,
  setIncludeSubfolders,
  maxSizeGb,
  setMaxSizeGb,
  minSizeGb,
  setMinSizeGb,
  minSizePerMinute,
  setMinSizePerMinute,
  resolutionBuckets,
  setResolutionBuckets,
  extensions,
  setExtensions,
  skipHevc,
  setSkipHevc,
  skipAv1,
  setSkipAv1,
  hideNotWorth,
  setHideNotWorth,
  preview,
  previewState,
  pickFolder,
  previewScan,
  applySelection,
  busy,
  onScanOptionChange,
  previewStale,
}) {
  const {
    convertCount,
    unqueuedConvertCount,
    filteredOutCount,
    skippedHiddenCount,
    notWorthHiddenCount,
  } = previewState;

  function updateResolutionBucket(id, checked) {
    setResolutionBuckets((existing) => ({ ...existing, [id]: checked }));
  }

  function updateExtension(id, checked) {
    setExtensions((existing) => ({ ...existing, [id]: checked }));
  }

  const selectedResolutionCount = RESOLUTION_FILTER_OPTIONS.filter(
    (option) => resolutionBuckets[option.id],
  ).length;
  const selectedExtensionCount = EXTENSION_FILTER_OPTIONS.filter(
    (option) => extensions[option.id],
  ).length;
  const activeExclusionCount = [skipHevc, skipAv1, hideNotWorth].filter(Boolean).length;
  const thresholdParts = [
    minSizeGb ? `≥${minSizeGb} GiB` : null,
    maxSizeGb ? `≤${maxSizeGb} GiB` : null,
    minSizePerMinute ? `≥${minSizePerMinute} MB/min` : null,
  ].filter(Boolean);

  return (
    <section className="advanced-input-panel" aria-label="Folder filters">
      <div className="advanced-folder-row">
        <input
          className="path-input"
          type="text"
          value={folder}
          onChange={(event) => setFolder(event.target.value)}
          placeholder="Folder to scan"
          title={folder}
        />
        <button className="ghost-action" type="button" onClick={pickFolder}>
          <FolderOpen size={16} />
          Pick Folder
        </button>
        <label className="check-control">
          <input
            type="checkbox"
            checked={includeSubfolders}
            onChange={(event) => {
              setIncludeSubfolders(event.target.checked);
              onScanOptionChange();
            }}
          />
          <span>Include subfolders</span>
        </label>
      </div>
      <div className="advanced-filter-menus">
        <details className="advanced-filter-menu">
          <summary>
            <span>Thresholds</span>
            <small>{thresholdParts.length ? thresholdParts.join(" · ") : "Any size"}</small>
          </summary>
          <div className="advanced-filter-menu-content threshold-fields">
            <label className="advanced-field">
              <span>Min size (GiB)</span>
              <input type="number" min="0.1" step="0.1" value={minSizeGb} onChange={(event) => setMinSizeGb(event.target.value)} placeholder="No minimum" />
            </label>
            <label className="advanced-field">
              <span>Max size (GiB)</span>
              <input type="number" min="0.1" step="0.1" value={maxSizeGb} onChange={(event) => setMaxSizeGb(event.target.value)} placeholder="No maximum" />
            </label>
            <label className="advanced-field">
              <span>Min MB/min</span>
              <input type="number" min="1" step="1" value={minSizePerMinute} onChange={(event) => setMinSizePerMinute(event.target.value)} placeholder="No minimum" />
            </label>
          </div>
        </details>
        <details className="advanced-filter-menu">
          <summary>
            <span>Resolution</span>
            <small>{selectedResolutionCount === RESOLUTION_FILTER_OPTIONS.length ? "All" : `${selectedResolutionCount} of ${RESOLUTION_FILTER_OPTIONS.length}`}</small>
          </summary>
          <div className="advanced-filter-menu-content filter-check-list">
            {RESOLUTION_FILTER_OPTIONS.map((option) => (
              <label className="check-control compact" key={option.id}>
                <input
                  type="checkbox"
                  checked={Boolean(resolutionBuckets[option.id])}
                  onChange={(event) => updateResolutionBucket(option.id, event.target.checked)}
                />
                <span>{option.label}</span>
              </label>
            ))}
          </div>
        </details>
        <details className="advanced-filter-menu">
          <summary>
            <span>File types</span>
            <small>{selectedExtensionCount === EXTENSION_FILTER_OPTIONS.length ? "All" : `${selectedExtensionCount} of ${EXTENSION_FILTER_OPTIONS.length}`}</small>
          </summary>
          <div className="advanced-filter-menu-content filter-check-list">
            {EXTENSION_FILTER_OPTIONS.map((option) => (
              <label className="check-control compact" key={option.id}>
                <input
                  type="checkbox"
                  checked={Boolean(extensions[option.id])}
                  onChange={(event) => updateExtension(option.id, event.target.checked)}
                />
                <span>{option.label}</span>
              </label>
            ))}
          </div>
        </details>
        <details className="advanced-filter-menu">
          <summary>
            <span>Exclusions</span>
            <small>{activeExclusionCount ? `${activeExclusionCount} active` : "None"}</small>
          </summary>
          <div className="advanced-filter-menu-content filter-check-list">
            <label className="check-control compact"><input type="checkbox" checked={skipHevc} onChange={(event) => setSkipHevc(event.target.checked)} /><span>Skip already HEVC</span></label>
            <label className="check-control compact"><input type="checkbox" checked={skipAv1} onChange={(event) => setSkipAv1(event.target.checked)} /><span>Skip already AV1</span></label>
            <label className="check-control compact"><input type="checkbox" checked={hideNotWorth} onChange={(event) => setHideNotWorth(event.target.checked)} /><span>Hide previously not worth</span></label>
          </div>
        </details>
      </div>
      <div className="advanced-actions-row">
        <button
          className="scan-button"
          type="button"
          onClick={previewScan}
          disabled={busy === "advanced-preview" || !folder.trim()}
        >
          <Search size={16} />
          Preview Scan
        </button>
        <button
          className="primary-action"
          type="button"
          onClick={applySelection}
          disabled={!unqueuedConvertCount || busy === "advanced-preview"}
        >
          <SlidersHorizontal size={16} />
          Add All {unqueuedConvertCount || "0"} to Transcode
        </button>
      </div>
      {preview ? (
        <div className="advanced-scan-summary" aria-label="Scan summary">
          <dl>
            <div><dt>Matches</dt><dd>{convertCount}</dd></div>
            <div><dt>Not queued</dt><dd>{unqueuedConvertCount}</dd></div>
            <div><dt>Filtered out</dt><dd>{filteredOutCount}</dd></div>
            {notWorthHiddenCount ? <div><dt>Not worth hidden</dt><dd>{notWorthHiddenCount}</dd></div> : null}
            {skippedHiddenCount ? <div><dt>Skipped hidden</dt><dd>{skippedHiddenCount}</dd></div> : null}
          </dl>
        </div>
      ) : null}
      {preview && previewStale ? (
        <div className="inline-warning">Folder scope changed. Run Preview Scan again.</div>
      ) : null}
    </section>
  );
}

export function AdvancedPreviewPanel({
  preview,
  previewState,
  queuedPaths,
  addItem,
  markNotWorth,
  openPath,
  busy,
}) {
  const { displayItems, convertCount, unqueuedConvertCount } = previewState;
  const [sortPreference, setSortPreference] = useState(loadAdvancedSortPreference);
  const sortKey = sortPreference.key;
  const sortDirection = sortPreference.direction;
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(24);
  const [copiedPath, setCopiedPath] = useState(null);
  const sortedItems = useMemo(
    () => sortAdvancedPreviewItems(displayItems, sortKey, sortDirection),
    [displayItems, sortDirection, sortKey],
  );
  const total = sortedItems.length;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const currentPage = Math.min(page, pageCount);
  const pageStart = (currentPage - 1) * pageSize;
  const pageEnd = Math.min(pageStart + pageSize, total);
  const visibleItems = sortedItems.slice(pageStart, pageEnd);

  useEffect(() => {
    try {
      window.localStorage.setItem(ADVANCED_SORT_STORAGE_KEY, JSON.stringify(sortPreference));
    } catch {
      // Sorting still works for this session when browser storage is unavailable.
    }
  }, [sortPreference]);

  function changeSort(nextKey) {
    setPage(1);
    setSortPreference((current) => (
      nextKey === current.key
        ? { ...current, direction: current.direction === "asc" ? "desc" : "asc" }
        : { key: nextKey, direction: nextKey === "filename" || nextKey === "codec" ? "asc" : "desc" }
    ));
  }

  async function copySourceSearch(item) {
    await copyText(sourceSearchText(item));
    setCopiedPath(item.path);
  }

  if (!preview) {
    return null;
  }

  const metaParts = [];
  const notWorthCount = displayItems.filter((item) => notWorthAnalysisDecision(item)).length;
  if (displayItems.length) {
    metaParts.push(`${convertCount} Matches · ${unqueuedConvertCount} Not Queued`);
    if (notWorthCount) {
      metaParts.push(`${notWorthCount} Previously Not Worth`);
    }
    metaParts.push(`Page ${currentPage} of ${pageCount}`);
  } else {
    metaParts.push("No matches");
  }

  return (
    <section className="panel advanced-preview-panel" aria-labelledby="advanced-preview-title">
      <PanelHeader
        icon={Search}
        title="Scan Preview"
        meta={metaParts.join(" · ")}
        titleId="advanced-preview-title"
      />
      {!displayItems.length ? (
        <div className="empty-list">No files matched your filters.</div>
      ) : (
        <>
          <div className="advanced-preview-toolbar">
            <label className="advanced-sort-control">
              <span>Sort</span>
              <select value={sortKey} onChange={(event) => changeSort(event.target.value)}>
                {ADVANCED_SORT_OPTIONS.map(([key, label]) => <option value={key} key={key}>{label}</option>)}
              </select>
            </label>
            <button
              className="ghost-action small advanced-sort-direction"
              type="button"
              onClick={() => setSortPreference((current) => ({
                ...current,
                direction: current.direction === "asc" ? "desc" : "asc",
              }))}
              title={`Sort ${sortDirection === "asc" ? "descending" : "ascending"}`}
            >
              {sortDirection === "asc" ? "Ascending ↑" : "Descending ↓"}
            </button>
            <span className="advanced-preview-toolbar-meta">{total} filtered files</span>
          </div>
          <div className="advanced-preview-grid">
            {visibleItems.map((item) => {
              const inQueue = queuedPaths.has(item.path);
              const canAdd = item.action === "convert" && !inQueue;
              const notWorthDecision = notWorthAnalysisDecision(item);
              const markBusy = busy === `mark-not-worth-${item.path}`;
              const searchText = sourceSearchText(item);
              return (
                <div className="advanced-preview-item" key={item.path}>
                  <div className="advanced-preview-card-top">
                    <div className="advanced-preview-file">
                      <button className="file-open-link" type="button" onClick={() => openPath("open_file", item.path)} title={item.path}>{basename(item.path)}</button>
                      {notWorthDecision ? <span className="preview-analysis-badge not-worth" title={analysisDecisionTitle(notWorthDecision)}>Not worth</span> : null}
                      {inQueue ? <span className="queued-label">Queued</span> : null}
                    </div>
                    <div className="advanced-preview-actions">
                    <button
                      className={`row-action icon-only preview-copy-action ${copiedPath === item.path ? "copied" : ""}`}
                      type="button"
                      onClick={() => copySourceSearch(item)}
                      title={`Copy ${searchText}`}
                      aria-label={`Copy search text for ${basename(item.path)}`}
                    >
                      {copiedPath === item.path ? <Check size={14} /> : <ClipboardCopy size={14} />}
                    </button>
                    <button
                      className="row-action icon-only"
                      type="button"
                      onClick={() => openPath("open_folder", item.path)}
                      title="Open folder"
                      aria-label={`Open folder for ${basename(item.path)}`}
                    >
                      <FolderOpen size={14} />
                    </button>
                    {item.action === "convert" ? (
                      !inQueue ? (
                        <>
                          {!notWorthDecision ? (
                            <button
                              className="row-action icon-only preview-not-worth-action"
                              type="button"
                              onClick={() => markNotWorth(item)}
                              disabled={markBusy || busy === "advanced-preview"}
                              title={`Mark ${basename(item.path)} as not worth`}
                              aria-label={`Mark ${basename(item.path)} as not worth`}
                            >
                              {markBusy ? <LoaderCircle className="spin" size={14} /> : <XCircle size={14} />}
                            </button>
                          ) : null}
                          <button
                            className={`row-action ${notWorthDecision ? "preview-add-anyway" : "icon-only"}`}
                            type="button"
                            onClick={() => addItem(item)}
                            disabled={!canAdd || busy === "advanced-preview"}
                            title={
                              notWorthDecision
                                ? `Add ${basename(item.path)} anyway; it is marked not worth`
                                : `Add ${basename(item.path)} to transcode queue`
                            }
                            aria-label={
                              notWorthDecision
                                ? `Add ${basename(item.path)} anyway`
                                : `Add ${basename(item.path)} to transcode queue`
                            }
                          >
                            <FilePlus2 size={14} />
                            {notWorthDecision ? <span>Add anyway</span> : null}
                          </button>
                        </>
                      ) : null
                    ) : (
                      <span className="muted">—</span>
                    )}
                    </div>
                  </div>
                  <div className="advanced-preview-metadata">
                    <span>{formatBytes(item.size_bytes)}</span>
                    <span>{formatSizePerMinute(item)}</span>
                    <span>{formatDurationSeconds(item)}</span>
                    <span>{item.resolution ?? "Unknown"}</span>
                    <span>{formatSimpleCodec(item)}</span>
                  </div>
                </div>
              );
            })}
          </div>
          <div className="advanced-pagination" aria-label="Scan preview pagination">
            <span className="advanced-page-range">
              {pageStart + 1}–{pageEnd} of {total}
            </span>
            <label className="advanced-page-size">
              <span>Items</span>
              <select
                value={pageSize}
                onChange={(event) => {
                  setPageSize(Number(event.target.value));
                  setPage(1);
                }}
              >
                {[24, 48, 96].map((value) => (
                  <option value={value} key={value}>{value}</option>
                ))}
              </select>
            </label>
            <div className="advanced-page-actions">
              <button
                className="ghost-action small"
                type="button"
                onClick={() => setPage(Math.max(1, currentPage - 1))}
                disabled={currentPage === 1}
              >
                Previous
              </button>
              <span>Page {currentPage} of {pageCount}</span>
              <button
                className="ghost-action small"
                type="button"
                onClick={() => setPage(Math.min(pageCount, currentPage + 1))}
                disabled={currentPage === pageCount}
              >
                Next
              </button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}

async function copyText(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // Fall through for non-secure LAN-hosted sessions.
    }
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  const copied = document.execCommand("copy");
  textarea.remove();
  if (!copied) {
    throw new Error("Clipboard copy failed");
  }
}

function loadAdvancedSortPreference() {
  try {
    const stored = window.localStorage.getItem(ADVANCED_SORT_STORAGE_KEY);
    return normalizeAdvancedSortPreference(stored ? JSON.parse(stored) : null);
  } catch {
    return normalizeAdvancedSortPreference(null);
  }
}
