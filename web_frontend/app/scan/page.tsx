'use client';

import Link from 'next/link';
import { createPortal } from 'react-dom';
import {
  ChangeEvent,
  DragEvent,
  MouseEvent as ReactMouseEvent,
  PointerEvent as ReactPointerEvent,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { requireOk, UiError, uiErrorMessage } from './ui-errors';
import { MANUAL_STATUS_LABELS, mergeRecordUpdate, MIN_MANUAL_EDGE, newManualKey, validManualBox } from './manual-audit';
import {
  computeContainedFitSize,
  computeTopLeftAnchorScroll,
  isCleanZoomClick,
  isMaxZoomIndex,
  nextZoomIndex,
  zoomScaleAt,
} from './zoom-utils';

type Box = [number, number, number, number];
type ViewMode = 'page' | 'overview' | 'module';
type EditableField = 'project' | 'revision' | 'author' | 'drawing_date' | 'module' | 'fai' | 'spc' | 'description' | 'nominal' | 'usl' | 'lsl' | 'hundred_percent' | 'dc' | 'points';

type InspectionRecord = {
  id: string;
  candidate_key: string;
  is_manual: boolean;
  sequence: number;
  project: string | null;
  revision: string | null;
  author: string | null;
  drawing_date: string | null;
  module: string | null;
  module_index: number;
  page_index: number;
  fai: string | null;
  spc: string | null;
  description: string | null;
  nominal: string | null;
  usl: string | null;
  lsl: string | null;
  hundred_percent: string | null;
  dc: string | null;
  points: string | null;
  page_width: number;
  page_height: number;
  model_bbox: Box;
  marker_bbox: Box | null;
  effective_bbox: Box;
  user_override: boolean;
  crop_version: number;
  crop_history_count: number;
  crop_history_index: number;
  crop_url: string;
  page_url: string;
  updated_at: string;
  extraction_status: keyof typeof MANUAL_STATUS_LABELS;
  extraction_error: string | null;
  recovery_status?: string | null;
  user_edited_fields?: string[];
};

type Stage1Module = {
  bbox_pixels: Box;
  description?: string;
  crop_url?: string;
};

type Stage2Cluster = {
  recovery_key: string;
  fai_number: string | null;
  bbox_pixels: Box;
};

type Stage2Module = {
  status?: string;
  tile_failures?: { tile: number; status: string; error?: string }[];
  tile_conflicts?: { reason: string }[];
  module_index: number;
  module_bbox_full_image: Box;
  module_width: number;
  module_height: number;
  valid_cluster_count: number;
  valid_clusters: Stage2Cluster[];
  visualization_url: string;
};

type ProgressPage = {
  page_index: number;
  page_width: number;
  page_height: number;
  has_overview: boolean;
  overview_url: string;
  stage1_modules: Stage1Module[];
  stage2_modules: Record<string, Stage2Module>;
  active_refinements: { candidate_key: string; module_index: number; fai_number: string | null; round_number: number; bbox: Box }[];
};

type ScanProgress = {
  inspection?: {
    total: number;
    completed: number;
    failed: number;
    estimated_seconds: number | null;
    sample_size: 0 | 1 | 10;
  } | null;
  stage1_pending?: number;
  stage1_module_count: number;
  candidate_count: number;
  refined_count: number;
  percent: number;
  pages: ProgressPage[];
};

type ScanRun = {
  id: string;
  pdf_name: string;
  status: 'queued' | 'rendering' | 'processing' | 'extracting' | 'completed' | 'partial_failed' | 'failed' | 'interrupted' | 'cancelling' | 'cancelled';
  queue_position?: number | null;
  project?: string | null;
  revision?: string | null;
  author?: string | null;
  drawing_date?: string | null;
  total_pages: number;
  current_page: number;
  current_module: number;
  error: string | null;
  records: InspectionRecord[];
  progress: ScanProgress;
};

type RowContextMenuItem = {
  id: string;
  label: string;
  danger?: boolean;
  disabled?: boolean;
  onSelect: () => void | Promise<void>;
};

type Overlay = {
  key: string;
  box: Box;
  label: string;
  point?: [number, number];
  kind?: 'box' | 'circle';
  selected?: boolean;
  onClick: () => void;
  onMouseEnter?: () => void;
  onMouseLeave?: () => void;
  hitboxOnly?: boolean;
};

type RefiningFrame = {
  key: string;
  box: Box;
  faiNumber?: string | null;
  roundNumber?: number;
};

const API_BASE = process.env.NEXT_PUBLIC_CLAW_VIEW_API ?? '';
const ACTIVE_RUN_STORAGE_KEY = 'claw-view.active-run.v1';
const apiUrl = (path: string) => `${API_BASE}${path}`;

type ActiveRunPointer = { run_id: string; backend_instance_id: string };

const RUN_STATUS_LABELS: Record<ScanRun['status'], string> = {
  queued: '正在排隊',
  rendering: '正在處理',
  processing: '正在處理',
  extracting: '正在擷取欄位',
  completed: '處理完成',
  partial_failed: '處理完成',
  failed: '處理失敗',
  interrupted: '任務已中斷',
  cancelling: '正在取消…',
  cancelled: '已取消',
};

function formatRemainingTime(seconds: number) {
  const rounded = Math.max(1, Math.round(seconds));
  if (rounded >= 3600) {
    const minutes = Math.round(rounded / 60);
    const hours = Math.floor(minutes / 60);
    return minutes % 60 ? `${hours} 小時 ${minutes % 60} 分鐘` : `${hours} 小時`;
  }
  if (rounded < 60) return `${rounded} 秒`;
  const minutes = Math.floor(rounded / 60);
  return rounded % 60 ? `${minutes} 分鐘 ${rounded % 60} 秒` : `${minutes} 分鐘`;
}

function InspectionProgress({ run }: { run: ScanRun }) {
  const inspection = run.progress.inspection;
  if (!inspection || inspection.total <= 0) return null;
  const { total, completed, failed, estimated_seconds: seconds, sample_size: sampleSize } = inspection;
  const showEstimate = (run.status === 'processing' || run.status === 'extracting') && completed + failed < total;
  return (
    <div className="inspection-progress">
      <span>檢驗點 <b>{completed}/{total}</b></span>
      {failed > 0 && <span className="inspection-failed">失敗 {failed}</span>}
      {showEstimate && (
        <span className="inspection-eta">
          <svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
            <circle cx="10" cy="10" r="8" />
            <path d="M10 5.5V10L13 12" />
          </svg>
          {sampleSize === 0 || seconds == null ? '估算中…' :
            `${sampleSize === 1 ? '初估剩餘' : '預計剩餘'} ${formatRemainingTime(seconds)}`}
        </span>
      )}
    </div>
  );
}

function EditableCell({ value, onSave, className = '', aiFilling = false }: {
  value: string | number | null | undefined;
  onSave: (value: string) => Promise<void>;
  className?: string;
  aiFilling?: boolean;
}) {
  const displayValue = value == null ? '' : String(value);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(displayValue);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const initialDraftRef = useRef(displayValue);
  const skipBlurSave = useRef(false);
  const showSkeleton = !saving && !displayValue && aiFilling;
  const save = async () => {
    if (draft === initialDraftRef.current) {
      setEditing(false);
      return;
    }
    setSaving(true);
    setError('');
    try {
      await onSave(draft);
      setEditing(false);
    } catch (saveError) {
      setError(uiErrorMessage(saveError, '儲存失敗'));
    } finally {
      setSaving(false);
    }
  };
  return editing ? (
    <input
      className={`editable-cell-input ${className}`}
      value={draft}
      autoFocus
      disabled={saving}
      aria-label="編輯儲存格"
      onClick={(event) => event.stopPropagation()}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        if (skipBlurSave.current) { skipBlurSave.current = false; return; }
        if (!saving) void save();
      }}
      onKeyDown={(event) => {
        if (event.key === 'Enter') event.currentTarget.blur();
        if (event.key === 'Escape') { skipBlurSave.current = true; setDraft(displayValue); setEditing(false); }
      }}
      title={error || undefined}
    />
  ) : (
    <button
      type="button"
      className={`editable-cell-value ${showSkeleton ? 'is-ai-skeleton' : ''} ${className}`}
      aria-label={!saving && !displayValue ? (error || '點選以編輯') : undefined}
      onClick={(event) => {
        event.stopPropagation();
        skipBlurSave.current = false;
        initialDraftRef.current = displayValue;
        setDraft(displayValue);
        setError('');
        setEditing(true);
      }}
      title={error || '點選以編輯'}
    >{saving ? '儲存中…' : showSkeleton ? <span className="editable-cell-skeleton" aria-hidden="true" /> : displayValue}</button>
  );
}

function CropPreview({ record, anchor, onClose }: {
  record: InspectionRecord;
  anchor: HTMLElement;
  onClose: () => void;
}) {
  const previewRef = useRef<HTMLDivElement>(null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const imageRef = useRef<HTMLImageElement>(null);
  const clickStartRef = useRef<{ pointerId: number; x: number; y: number } | null>(null);
  const pendingScrollRef = useRef<{ left: number; top: number } | null>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  const [zoomIndex, setZoomIndex] = useState(0);
  const [lockedBase, setLockedBase] = useState<{
    viewportWidth: number;
    viewportHeight: number;
    imageWidth: number;
    imageHeight: number;
  } | null>(null);
  const zoom = zoomScaleAt(zoomIndex);
  const isZoomed = zoom > 1 && lockedBase !== null;

  useEffect(() => {
    const updatePosition = () => {
      const preview = previewRef.current;
      if (!preview) return;
      if (!anchor.isConnected) { onClose(); return; }
      const anchorRect = anchor.getBoundingClientRect();
      const rowRect = (anchor.closest('tr') ?? anchor).getBoundingClientRect();
      const tableViewport = anchor.closest('.inspection-table-scroll')?.getBoundingClientRect();
      if (tableViewport && (rowRect.bottom <= tableViewport.top || rowRect.top >= tableViewport.bottom)) {
        onClose();
        return;
      }
      const gap = 8;
      const edge = 12;
      const headerHeight = preview.querySelector('.crop-preview-header')?.getBoundingClientRect().height ?? 0;
      const imageMaxHeight = Math.max(0, rowRect.top - gap - edge - headerHeight - 18);
      preview.style.setProperty('--crop-preview-image-max-height', `${imageMaxHeight}px`);
      const previewRect = preview.getBoundingClientRect();
      const left = Math.max(edge, Math.min(
        window.innerWidth - previewRect.width - edge,
        anchorRect.left + anchorRect.width / 2 - previewRect.width / 2,
      ));
      const top = Math.max(edge, rowRect.top - previewRect.height - gap);
      setPosition({ left, top });
    };
    const onScroll = (event: Event) => {
      if (event.target instanceof Node && previewRef.current?.contains(event.target)) return;
      updatePosition();
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && (previewRef.current?.contains(target) || anchor.contains(target))) return;
      if (target instanceof Element && target.closest('.drawing-panel')) return;
      onClose();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    const observer = new ResizeObserver(updatePosition);
    if (previewRef.current) observer.observe(previewRef.current);
    observer.observe(anchor);
    const table = anchor.closest('table');
    if (table) observer.observe(table);
    updatePosition();
    window.addEventListener('resize', updatePosition);
    document.addEventListener('scroll', onScroll, true);
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', updatePosition);
      document.removeEventListener('scroll', onScroll, true);
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [anchor, onClose, record.crop_version, record.updated_at]);

  useLayoutEffect(() => {
    const pending = pendingScrollRef.current;
    const viewport = viewportRef.current;
    if (!pending || !viewport) return;
    viewport.scrollLeft = pending.left;
    viewport.scrollTop = pending.top;
    pendingScrollRef.current = null;
  }, [zoomIndex]);

  const stepZoom = () => {
    const viewport = viewportRef.current;
    const image = imageRef.current;
    if (!viewport || !image) return;
    const nextIndex = nextZoomIndex(zoomIndex);
    const nextZoom = zoomScaleAt(nextIndex);
    if (zoomIndex === 0 && nextZoom > 1) {
      const viewportRect = viewport.getBoundingClientRect();
      const imageRect = image.getBoundingClientRect();
      if (viewportRect.width <= 0 || viewportRect.height <= 0 || imageRect.width <= 0 || imageRect.height <= 0) return;
      setLockedBase({
        viewportWidth: viewportRect.width,
        viewportHeight: viewportRect.height,
        imageWidth: imageRect.width,
        imageHeight: imageRect.height,
      });
    } else if (nextZoom <= 1) {
      setLockedBase(null);
    }
    pendingScrollRef.current = computeTopLeftAnchorScroll({
      scrollLeft: viewport.scrollLeft,
      scrollTop: viewport.scrollTop,
      prevZoom: zoom,
      nextZoom,
    });
    setZoomIndex(nextIndex);
  };

  return createPortal(
    <div
      ref={previewRef}
      className="crop-preview"
      role="dialog"
      aria-label={`FAI ${record.fai ?? '—'} 目前的完整截圖`}
      style={{ left: position?.left ?? 0, top: position?.top ?? 0, visibility: position ? 'visible' : 'hidden' }}
    >
      <div className="crop-preview-header">
        <strong>FAI {record.fai ?? '—'} · 目前的完整截圖</strong>
        <button type="button" aria-label="關閉截圖預覽" onClick={onClose}>×</button>
      </div>
      <div
        ref={viewportRef}
        className={`crop-preview-viewport zoom-scroll-viewport ${isZoomed ? 'is-zoomed' : ''}`}
        style={isZoomed ? { width: `${lockedBase.viewportWidth}px`, height: `${lockedBase.viewportHeight}px` } : undefined}
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          ref={imageRef}
          className={`crop-preview-image zoomable-surface ${isMaxZoomIndex(zoomIndex) ? 'is-zoom-out' : 'is-zoom-in'}`}
          src={`${apiUrl(record.crop_url)}?v=${record.crop_version}-${encodeURIComponent(record.updated_at)}`}
          alt={`FAI ${record.fai ?? '—'} 目前的完整截圖`}
          draggable={false}
          style={isZoomed ? {
            width: `${Math.round(lockedBase.imageWidth * zoom)}px`,
            height: `${Math.round(lockedBase.imageHeight * zoom)}px`,
          } : undefined}
          onDragStart={(event) => event.preventDefault()}
          onPointerDown={(event) => {
            if (event.button !== 0) return;
            clickStartRef.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
          }}
          onPointerUp={(event) => {
            const start = clickStartRef.current;
            if (!start || start.pointerId !== event.pointerId) return;
            clickStartRef.current = null;
            if (isCleanZoomClick(start.x, start.y, event.clientX, event.clientY)) stepZoom();
          }}
          onPointerCancel={() => { clickStartRef.current = null; }}
        />
      </div>
    </div>,
    document.body,
  );
}

function RowContextMenu({ x, y, title, items, onClose }: {
  x: number;
  y: number;
  title: string;
  items: RowContextMenuItem[];
  onClose: () => void;
}) {
  const menuRef = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);

  useEffect(() => {
    const updatePosition = () => {
      const menu = menuRef.current;
      if (!menu) return;
      const edge = 8;
      const rect = menu.getBoundingClientRect();
      const left = x + rect.width + edge > window.innerWidth
        ? Math.max(edge, x - rect.width)
        : Math.max(edge, x);
      const top = y + rect.height + edge > window.innerHeight
        ? Math.max(edge, y - rect.height)
        : Math.max(edge, y);
      setPosition({ left, top });
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && menuRef.current?.contains(target)) return;
      if (event.button === 2 && target instanceof Element && target.closest('.row-no-cell')) return;
      onClose();
    };
    const onContextMenu = (event: MouseEvent) => {
      const target = event.target;
      if (target instanceof Node && menuRef.current?.contains(target)) {
        event.preventDefault();
        return;
      }
      if (target instanceof Element && target.closest('.row-no-cell')) return;
      onClose();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
      }
    };
    const onScroll = (event: Event) => {
      const target = event.target;
      if (target instanceof Element && target.closest('.drawing-panel')) return;
      onClose();
    };
    updatePosition();
    window.addEventListener('resize', onClose);
    document.addEventListener('scroll', onScroll, true);
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('contextmenu', onContextMenu, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('resize', onClose);
      document.removeEventListener('scroll', onScroll, true);
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('contextmenu', onContextMenu, true);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [items.length, onClose, x, y]);

  return createPortal(
    <div
      ref={menuRef}
      className="row-context-menu"
      role="menu"
      aria-label={`${title} 操作選單`}
      style={{ left: position?.left ?? x, top: position?.top ?? y, visibility: position ? 'visible' : 'hidden' }}
      onClick={(event) => event.stopPropagation()}
    >
      <div className="row-context-menu-header">{title}</div>
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          role="menuitem"
          className={`row-context-menu-item ${item.danger ? 'is-danger' : ''}`}
          disabled={item.disabled}
          onClick={() => void item.onSelect()}
        >
          {item.label}
        </button>
      ))}
    </div>,
    document.body,
  );
}

function clampBox(box: Box, width: number, height: number): Box {
  const x1 = Math.max(0, Math.min(width - 8, Math.round(box[0])));
  const y1 = Math.max(0, Math.min(height - 8, Math.round(box[1])));
  const x2 = Math.max(x1 + 8, Math.min(width, Math.round(box[2])));
  const y2 = Math.max(y1 + 8, Math.min(height, Math.round(box[3])));
  return [x1, y1, x2, y2];
}

function boxEquals(a: Box | null, b: Box | null): boolean {
  return Boolean(a && b && a[0] === b[0] && a[1] === b[1] && a[2] === b[2] && a[3] === b[3]);
}

function isInteractiveDrawingTarget(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest('button, .inline-crop-box, .crop-handle, .audit-marker'));
}

function InteractiveDrawing({
  imageUrl,
  alt,
  coordinateWidth,
  coordinateHeight,
  selection,
  selectionLabel,
  overlays,
  refiningFrames,
  onSave,
  onDraftChange,
  onSaveError,
  syncSelection = false,
  drawMode = false,
  onDrawComplete,
  zoomable = true,
  zoomIndex = 0,
  baseWidth = 0,
  onZoomStep,
}: {
  imageUrl: string;
  alt: string;
  coordinateWidth: number;
  coordinateHeight: number;
  selection: Box | null;
  selectionLabel?: string;
  overlays?: Overlay[];
  refiningFrames?: RefiningFrame[];
  onSave?: (box: Box) => Promise<void>;
  onDraftChange?: (box: Box) => void;
  onSaveError?: (error: unknown) => void;
  syncSelection?: boolean;
  drawMode?: boolean;
  onDrawComplete?: (box: Box) => void;
  zoomable?: boolean;
  zoomIndex?: number;
  baseWidth?: number;
  onZoomStep?: () => void;
}) {
  const layerRef = useRef<HTMLDivElement>(null);
  const draftRef = useRef<Box | null>(selection);
  const dragRef = useRef<{
    mode: 'move' | 'nw' | 'ne' | 'sw' | 'se';
    x: number;
    y: number;
    box: Box;
  } | null>(null);
  const zoomClickStartRef = useRef<{ pointerId: number; x: number; y: number } | null>(null);
  const [draft, setDraft] = useState<Box | null>(selection);
  const [saving, setSaving] = useState(false);
  const [drawBox, setDrawBox] = useState<Box | null>(null);
  const drawStartRef = useRef<[number, number] | null>(null);

  useEffect(() => {
    if (!syncSelection) return;
    if (dragRef.current) return;
    draftRef.current = selection;
    setDraft(selection);
  }, [selection, syncSelection]);

  const safeWidth = Math.max(1, coordinateWidth);
  const safeHeight = Math.max(1, coordinateHeight);
  const zoom = zoomable ? zoomScaleAt(zoomIndex) : 1;
  const layerStyle = zoomable && zoom > 1 && baseWidth > 0
    ? { width: `${Math.round(baseWidth * zoom)}px` }
    : undefined;
  const zoomCursorClass = zoomable && !drawMode
    ? (isMaxZoomIndex(zoomIndex) ? 'zoomable-surface is-zoom-out' : 'zoomable-surface is-zoom-in')
    : '';

  const setDraftValue = (box: Box) => {
    draftRef.current = box;
    setDraft(box);
    onDraftChange?.(box);
  };

  const beginDrag = (
    event: ReactPointerEvent<HTMLDivElement | HTMLSpanElement>,
    mode: 'move' | 'nw' | 'ne' | 'sw' | 'se',
  ) => {
    if (!draftRef.current) return;
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = { mode, x: event.clientX, y: event.clientY, box: draftRef.current };
  };

  const moveDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    const start = dragRef.current;
    const layer = layerRef.current;
    if (!start || !layer) return;
    const rect = layer.getBoundingClientRect();
    const dx = (event.clientX - start.x) * safeWidth / rect.width;
    const dy = (event.clientY - start.y) * safeHeight / rect.height;
    let [x1, y1, x2, y2] = start.box;
    if (start.mode === 'move') {
      const width = x2 - x1;
      const height = y2 - y1;
      x1 = Math.max(0, Math.min(coordinateWidth - width, x1 + dx));
      y1 = Math.max(0, Math.min(coordinateHeight - height, y1 + dy));
      x2 = x1 + width;
      y2 = y1 + height;
    } else {
      if (start.mode.includes('w')) x1 = Math.max(0, Math.min(x2 - 8, x1 + dx));
      if (start.mode.includes('e')) x2 = Math.min(coordinateWidth, Math.max(x1 + 8, x2 + dx));
      if (start.mode.includes('n')) y1 = Math.max(0, Math.min(y2 - 8, y1 + dy));
      if (start.mode.includes('s')) y2 = Math.min(coordinateHeight, Math.max(y1 + 8, y2 + dy));
    }
    setDraftValue([x1, y1, x2, y2]);
  };

  const endDrag = async () => {
    const start = dragRef.current;
    if (!start || !draftRef.current || !onSave) return;
    dragRef.current = null;
    const next = clampBox(draftRef.current, coordinateWidth, coordinateHeight);
    const prev = clampBox(start.box, coordinateWidth, coordinateHeight);
    setDraftValue(next);
    if (boxEquals(next, prev)) return;
    setSaving(true);
    try {
      await onSave(next);
    } catch (error) {
      if (onSaveError) onSaveError(error);
      else throw error;
    } finally {
      setSaving(false);
    }
  };

  const percentStyle = (box: Box) => ({
    left: `${box[0] / safeWidth * 100}%`,
    top: `${box[1] / safeHeight * 100}%`,
    width: `${(box[2] - box[0]) / safeWidth * 100}%`,
    height: `${(box[3] - box[1]) / safeHeight * 100}%`,
  });

  const pointStyle = (point: [number, number]) => ({
    left: `${point[0] / safeWidth * 100}%`,
    top: `${point[1] / safeHeight * 100}%`,
  });

  const pointerToImage = (event: ReactPointerEvent<HTMLDivElement>): [number, number] => {
    const rect = layerRef.current?.getBoundingClientRect();
    if (!rect) return [0, 0];
    return [
      (event.clientX - rect.left) / rect.width * safeWidth,
      (event.clientY - rect.top) / rect.height * safeHeight,
    ];
  };

  const handleLayerPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (drawMode) {
      zoomClickStartRef.current = null;
      if (!onDrawComplete || isInteractiveDrawingTarget(event.target)) return;
      event.preventDefault();
      event.currentTarget.setPointerCapture(event.pointerId);
      const point = pointerToImage(event);
      drawStartRef.current = point;
      setDrawBox([point[0], point[1], point[0], point[1]]);
      return;
    }
    if (zoomable && onZoomStep && event.button === 0 && !isInteractiveDrawingTarget(event.target)) {
      zoomClickStartRef.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
    } else {
      zoomClickStartRef.current = null;
    }
  };

  const handleLayerPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!drawStartRef.current) return;
    const [sx, sy] = drawStartRef.current;
    const [x, y] = pointerToImage(event);
    setDrawBox([Math.min(sx, x), Math.min(sy, y), Math.max(sx, x), Math.max(sy, y)]);
  };

  const handleLayerPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (drawStartRef.current) {
      const [sx, sy] = drawStartRef.current;
      const [x, y] = pointerToImage(event);
      drawStartRef.current = null;
      const next = clampBox([Math.min(sx, x), Math.min(sy, y), Math.max(sx, x), Math.max(sy, y)], coordinateWidth, coordinateHeight);
      setDrawBox(null);
      onDrawComplete?.(next);
      return;
    }
    const start = zoomClickStartRef.current;
    if (!start || start.pointerId !== event.pointerId) return;
    zoomClickStartRef.current = null;
    if (
      zoomable &&
      !drawMode &&
      onZoomStep &&
      !isInteractiveDrawingTarget(event.target) &&
      isCleanZoomClick(start.x, start.y, event.clientX, event.clientY)
    ) {
      onZoomStep();
    }
  };

  return (
    <div
      ref={layerRef}
      className={`drawing-image-layer ${drawMode ? 'is-drawing' : ''} ${zoomCursorClass}`}
      style={layerStyle}
      onPointerDown={handleLayerPointerDown}
      onPointerMove={handleLayerPointerMove}
      onPointerUp={handleLayerPointerUp}
      onPointerCancel={() => {
        drawStartRef.current = null;
        zoomClickStartRef.current = null;
        setDrawBox(null);
      }}
    >
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img className="drawing-source-image" src={imageUrl} alt={alt} draggable={false} onDragStart={(event) => event.preventDefault()} />
      {refiningFrames?.map((frame) => {
        const badgeText = frame.faiNumber
          ? `FAI ${frame.faiNumber}${frame.roundNumber ? ` · R${frame.roundNumber}` : ''}`
          : frame.roundNumber
            ? `掃描中 · R${frame.roundNumber}`
            : '掃描中';
        return (
          <div key={frame.key} className="refinement-frame" style={percentStyle(frame.box)} aria-hidden="true">
            <span className="refinement-scan" />
            <span className="refinement-corner refinement-corner-tl" />
            <span className="refinement-corner refinement-corner-tr" />
            <span className="refinement-corner refinement-corner-bl" />
            <span className="refinement-corner refinement-corner-br" />
            <span className="refinement-badge"><i />{badgeText}</span>
          </div>
        );
      })}
      {overlays?.map((overlay) => (
        overlay.kind === 'circle' && overlay.point ? (
          <div key={overlay.key} className="audit-marker-position" style={pointStyle(overlay.point)}>
            <button
              type="button"
              className={`audit-marker ${overlay.selected ? 'is-selected' : ''}`}
              aria-label={`審核 FAI ${overlay.label}`}
              aria-pressed={overlay.selected}
              onPointerDown={(event) => event.stopPropagation()}
              onMouseEnter={overlay.onMouseEnter}
              onMouseLeave={overlay.onMouseLeave}
              onFocus={overlay.onMouseEnter}
              onBlur={overlay.onMouseLeave}
              onClick={(event) => {
                event.stopPropagation();
                overlay.onClick();
              }}
            >{overlay.label}</button>
          </div>
        ) : (
          <div
            key={overlay.key}
            className={`progress-overlay ${overlay.hitboxOnly ? 'overview-module-hitbox' : ''}`}
            style={percentStyle(overlay.box)}
          >
            <button type="button" className={`progress-click-box ${overlay.hitboxOnly ? 'overview-hitbox' : ''}`} aria-label={overlay.hitboxOnly ? `開啟 ${overlay.label}` : `選擇 ${overlay.label}`} title={overlay.hitboxOnly ? `開啟 ${overlay.label}` : undefined} onClick={overlay.onClick}>
              <span>{overlay.label}</span>
            </button>
          </div>
        )
      ))}
      {drawBox && <div className="audit-new-box" style={percentStyle(drawBox)} aria-label="手動框選預覽" />}
      {draft && !drawMode && (
        <div
          className={`inline-crop-box ${saving ? 'is-saving' : ''}`}
          style={percentStyle(draft)}
          onPointerDown={(event) => beginDrag(event, 'move')}
          onPointerMove={moveDrag}
          onPointerUp={() => void endDrag()}
          onPointerCancel={() => {
            dragRef.current = null;
            draftRef.current = selection;
            setDraft(selection);
          }}
        >
          <span className="inline-crop-label">{saving ? '正在儲存…' : `${selectionLabel ?? '截圖'} · 拖曳調整`}</span>
          {(['nw', 'ne', 'sw', 'se'] as const).map((corner) => (
            <span key={corner} className={`crop-handle crop-handle-${corner}`} onPointerDown={(event) => beginDrag(event, corner)} />
          ))}
        </div>
      )}
    </div>
  );
}

function AuditCropCanvas({ imageUrl, bbox, markerBox, pageWidth, pageHeight, label }: {
  imageUrl: string;
  bbox: Box;
  markerBox: Box | null;
  pageWidth: number;
  pageHeight: number;
  label: string;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const imageRef = useRef<HTMLImageElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const clickStartRef = useRef<{ pointerId: number; x: number; y: number } | null>(null);
  const pendingScrollRef = useRef<{ left: number; top: number } | null>(null);
  const [imageReady, setImageReady] = useState(false);
  const [zoomIndex, setZoomIndex] = useState(0);
  const [wrapSize, setWrapSize] = useState<{ width: number; height: number }>({ width: 0, height: 0 });

  const cropGeometry = useMemo(() => {
    const [x1, y1, x2, y2] = clampBox(bbox, pageWidth, pageHeight);
    const cropWidth = x2 - x1;
    const cropHeight = y2 - y1;
    const scale = Math.min(1, 2400 / cropWidth, 1800 / cropHeight);
    return {
      x1,
      y1,
      cropWidth,
      cropHeight,
      scale,
      canvasWidth: Math.max(1, Math.round(cropWidth * scale)),
      canvasHeight: Math.max(1, Math.round(cropHeight * scale)),
    };
  }, [bbox, pageHeight, pageWidth]);

  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const syncWrapSize = () => {
      const rect = wrap.getBoundingClientRect();
      const width = Math.round(rect.width);
      const height = Math.round(rect.height);
      setWrapSize((current) => current.width === width && current.height === height ? current : { width, height });
    };
    const observer = new ResizeObserver(syncWrapSize);
    observer.observe(wrap);
    syncWrapSize();
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const image = imageRef.current;
    const canvas = canvasRef.current;
    if (!imageReady || !image?.naturalWidth || !canvas) return;
    const { x1, y1, cropWidth, cropHeight, scale, canvasWidth, canvasHeight } = cropGeometry;
    canvas.width = canvasWidth;
    canvas.height = canvasHeight;
    const context = canvas.getContext('2d');
    if (!context) return;
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, x1, y1, cropWidth, cropHeight, 0, 0, canvas.width, canvas.height);
    if (markerBox) {
      const [mx1, my1, mx2, my2] = clampBox(markerBox, pageWidth, pageHeight);
      const markerPad = Math.max(3, Math.round(Math.max(mx2 - mx1, my2 - my1) * 0.08));
      const left = Math.max(0, mx1 - x1 - markerPad);
      const top = Math.max(0, my1 - y1 - markerPad);
      const right = Math.min(cropWidth, mx2 - x1 + markerPad);
      const bottom = Math.min(cropHeight, my2 - y1 + markerPad);
      if (left < right && top < bottom) {
        context.strokeStyle = 'rgb(220, 0, 0)';
        context.lineWidth = Math.max(2, Math.round(Math.min(cropWidth, cropHeight) * 0.004)) * scale;
        context.strokeRect(left * scale, top * scale, (right - left) * scale, (bottom - top) * scale);
      }
    }
  }, [cropGeometry, imageReady, markerBox, pageHeight, pageWidth]);

  useLayoutEffect(() => {
    const pending = pendingScrollRef.current;
    const wrap = wrapRef.current;
    if (!pending || !wrap) return;
    wrap.scrollLeft = pending.left;
    wrap.scrollTop = pending.top;
    pendingScrollRef.current = null;
  }, [zoomIndex]);

  const zoom = zoomScaleAt(zoomIndex);
  const fitSize = useMemo(
    () => computeContainedFitSize(cropGeometry.canvasWidth, cropGeometry.canvasHeight, wrapSize.width, wrapSize.height, false),
    [cropGeometry.canvasHeight, cropGeometry.canvasWidth, wrapSize.height, wrapSize.width],
  );
  const isZoomed = zoom > 1 && fitSize.width > 0 && fitSize.height > 0;

  const stepZoom = () => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    if (wrapSize.width <= 0 || wrapSize.height <= 0) {
      const rect = wrap.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        setWrapSize({ width: Math.round(rect.width), height: Math.round(rect.height) });
      }
    }
    const nextIndex = nextZoomIndex(zoomIndex);
    const nextZoom = zoomScaleAt(nextIndex);
    pendingScrollRef.current = computeTopLeftAnchorScroll({
      scrollLeft: wrap.scrollLeft,
      scrollTop: wrap.scrollTop,
      prevZoom: zoom,
      nextZoom,
    });
    setZoomIndex(nextIndex);
  };

  return (
    <div ref={wrapRef} className={`audit-crop-canvas-wrap zoom-scroll-viewport ${isZoomed ? 'is-zoomed' : ''}`}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img ref={imageRef} className="audit-crop-source" src={imageUrl} alt="" aria-hidden="true" draggable={false} onLoad={() => setImageReady(true)} />
      <canvas
        ref={canvasRef}
        className={`audit-crop-canvas zoomable-surface ${isMaxZoomIndex(zoomIndex) ? 'is-zoom-out' : 'is-zoom-in'}`}
        aria-label={label}
        style={isZoomed ? {
          width: `${Math.round(fitSize.width * zoom)}px`,
          height: `${Math.round(fitSize.height * zoom)}px`,
        } : undefined}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          clickStartRef.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
        }}
        onPointerUp={(event) => {
          const start = clickStartRef.current;
          if (!start || start.pointerId !== event.pointerId) return;
          clickStartRef.current = null;
          if (isCleanZoomClick(start.x, start.y, event.clientX, event.clientY)) stepZoom();
        }}
        onPointerCancel={() => { clickStartRef.current = null; }}
      />
    </div>
  );
}

function AuditPanel({
  record,
  pageImageUrl,
  bbox,
  onUpdateField,
  onRetry,
  retrying,
  error,
}: {
  record: InspectionRecord;
  pageImageUrl: string;
  bbox: Box;
  onUpdateField: (field: EditableField, value: string) => Promise<void>;
  onRetry?: () => void;
  retrying: boolean;
  error: string;
}) {
  const failed = record.is_manual && record.extraction_status === 'failed';
  const pending = record.is_manual && !record.crop_url;
  const status = pending
    ? (failed ? record.extraction_error : '正在儲存選框…')
    : record.is_manual
      ? `人工截圖 · ${MANUAL_STATUS_LABELS[record.extraction_status]}`
      : record.user_override ? '人工截圖' : '模型截圖';
  const fields: { label: string; field: EditableField | null; value: string | null }[] = [
    { label: 'MODULE', field: 'module', value: record.module },
    { label: 'PAGE', field: null, value: `page ${record.page_index}` },
    { label: 'FAI', field: 'fai', value: record.fai },
    { label: 'SPC', field: 'spc', value: record.spc },
    { label: 'DESCRIPTION', field: 'description', value: record.description },
    { label: 'NOMINAL', field: 'nominal', value: record.nominal },
    { label: 'USL', field: 'usl', value: record.usl },
    { label: 'LSL', field: 'lsl', value: record.lsl },
    { label: '100%', field: 'hundred_percent', value: record.hundred_percent },
    { label: 'DC', field: 'dc', value: record.dc },
    { label: 'POINTS', field: 'points', value: record.points },
  ];

  return (
    <div className="audit-panel">
      <div className="audit-record-header">
        <div><span className="panel-kicker">AUDIT MODE · PAGE {record.page_index}</span><h1>FAI {record.fai ?? '—'}</h1></div>
        <div className="audit-record-actions">
          <span role="status" className={`audit-save-state ${error || failed ? 'has-error' : ''}`}>{error || status}</span>
          {onRetry && <button type="button" className="audit-draw-toggle" disabled={retrying} onClick={onRetry}>
            {retrying ? '送出中…' : pending ? '重新送出' : '重新辨識'}
          </button>}
        </div>
      </div>
      <div className="audit-fields" aria-label={`FAI ${record.fai ?? '—'} 檢驗欄位`}>
        {fields.map(({ label, field, value }) => {
          const modelFilling = Boolean(field && record.extraction_status === 'processing' && !value && !record.user_edited_fields?.includes(field));
          return <div key={label} className={`audit-field audit-field-${field ?? 'page'} ${modelFilling ? 'is-model-filling' : ''}`}>
            <span>{label}</span>
            {field
              ? <EditableCell value={value} aiFilling={modelFilling} onSave={(next) => onUpdateField(field, next)} />
              : <strong>{value}</strong>}
          </div>;
        })}
      </div>
      <div className="audit-images">
        <section className="audit-image-card">
          <header><strong>FAI 截圖</strong><span>完整選取範圍 · 拖曳右側圖框即可即時更新</span></header>
          <AuditCropCanvas
            key={record.id}
            imageUrl={pageImageUrl}
            bbox={bbox}
            markerBox={record.marker_bbox}
            pageWidth={record.page_width}
            pageHeight={record.page_height}
            label={`FAI ${record.fai ?? '—'} 目前的截圖`}
          />
        </section>
      </div>
    </div>
  );
}

function AuditFaiSelector({ records, selectedId, onSelect }: {
  records: InspectionRecord[];
  selectedId: string;
  onSelect: (record: InspectionRecord) => void;
}) {
  return <div className="audit-fai-selector" aria-label="切換審核 FAI">
    {records.map((record) => <button
      key={record.id}
      type="button"
      className={record.id === selectedId ? 'is-selected' : ''}
      aria-pressed={record.id === selectedId}
      onClick={() => onSelect(record)}
    >{record.fai ?? '—'}</button>)}
  </div>;
}

function CropHistoryControls({
  count,
  index,
  busy,
  isModelSource,
  onSelect,
}: {
  count: number;
  index: number;
  busy: boolean;
  isModelSource: boolean;
  onSelect: (targetIndex: number) => void;
}) {
  if (count <= 1) return null;
  return (
    <div className="crop-history-controls" role="group" aria-label="框選歷史版本">
      <button
        type="button"
        className="crop-history-button"
        disabled={busy || index <= 0}
        onClick={() => onSelect(index - 1)}
      >‹ 上一框選</button>
      <span
        className="crop-history-indicator"
        title={isModelSource ? '目前為模型原始截圖' : '目前為人工框選版本'}
      >{index + 1}/{count}</span>
      <button
        type="button"
        className="crop-history-button"
        disabled={busy || index >= count - 1}
        onClick={() => onSelect(index + 1)}
      >下一框選 ›</button>
    </div>
  );
}

export default function ScanPage() {
  const inputRef = useRef<HTMLInputElement>(null);
  const activeRunIdRef = useRef<string | null>(null);
  const [run, setRun] = useState<ScanRun | null>(null);
  const [isRestoring, setIsRestoring] = useState(true);
  const [auditMode, setAuditMode] = useState(false);
  const [hoveredAuditId, setHoveredAuditId] = useState<string | null>(null);
  const [lockedAuditId, setLockedAuditId] = useState<string | null>(null);
  const lockedAuditIdRef = useRef<string | null>(null);
  const [auditDraft, setAuditDraft] = useState<{ recordId: string; bbox: Box } | null>(null);
  const [manualPendingRecords, setManualPendingRecords] = useState<InspectionRecord[]>([]);
  const [manualDrawMode, setManualDrawMode] = useState<'page' | 'module' | null>(null);
  const [manualDrawError, setManualDrawError] = useState('');
  const manualEditsRef = useRef<Record<string, Partial<Record<EditableField, string | null>>>>({});
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [auditError, setAuditError] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [previewRecordId, setPreviewRecordId] = useState<string | null>(null);
  const [previewAnchor, setPreviewAnchor] = useState<HTMLElement | null>(null);
  const [rowContextMenu, setRowContextMenu] = useState<{ x: number; y: number; recordId: string } | null>(null);
  const [deletingRecordId, setDeletingRecordId] = useState<string | null>(null);
  const [switchingCrop, setSwitchingCrop] = useState(false);
  const mutationSeqRef = useRef(0);
  const [pageFrameRequested, setPageFrameRequested] = useState(false);
  const drawingViewportRef = useRef<HTMLDivElement>(null);
  const [drawingZoom, setDrawingZoom] = useState<{
    index: number;
    scroll: { left: number; top: number } | null;
  }>({ index: 0, scroll: null });
  const [drawingBaseWidth, setDrawingBaseWidth] = useState(0);
  const [viewMode, setViewMode] = useState<ViewMode>('page');
  const [viewPage, setViewPage] = useState(0);
  const [viewModule, setViewModule] = useState<number | null>(null);
  const [uploading, setUploading] = useState(false);
  const [draggingFile, setDraggingFile] = useState(false);
  const [error, setError] = useState('');
  const [exporting, setExporting] = useState(false);
  const [exportingImages, setExportingImages] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [editError, setEditError] = useState('');
  const [leftWidth, setLeftWidth] = useState(50);
  const resizeRef = useRef<{ startX: number; startWidth: number } | null>(null);
  useEffect(() => { lockedAuditIdRef.current = lockedAuditId; }, [lockedAuditId]);
  const showDrawingViewport = Boolean(
    !isRestoring &&
    run &&
    run.status !== 'queued' &&
    !((run.status === 'rendering' || run.status === 'processing') && !run.total_pages),
  );
  const resetDrawingZoom = useCallback(() => {
    setDrawingZoom({ index: 0, scroll: { left: 0, top: 0 } });
  }, []);
  const handleDrawingZoomStep = useCallback(() => {
    const viewport = drawingViewportRef.current;
    if (!viewport) return;
    if (drawingBaseWidth <= 0) {
      const measured = Math.max(160, Math.round(viewport.clientWidth - 56));
      if (measured > 0) setDrawingBaseWidth(measured);
    }
    const prevZoom = zoomScaleAt(drawingZoom.index);
    const nextIndex = nextZoomIndex(drawingZoom.index);
    const nextZoom = zoomScaleAt(nextIndex);
    setDrawingZoom({
      index: nextIndex,
      scroll: computeTopLeftAnchorScroll({
        scrollLeft: viewport.scrollLeft,
        scrollTop: viewport.scrollTop,
        prevZoom,
        nextZoom,
        paddingLeft: 28,
        paddingTop: 72,
      }),
    });
  }, [drawingBaseWidth, drawingZoom.index]);
  useEffect(() => {
    if (!showDrawingViewport) return;
    const viewport = drawingViewportRef.current;
    if (!viewport) return;
    const syncBaseWidth = () => {
      const next = Math.max(160, Math.round(viewport.clientWidth - 56));
      setDrawingBaseWidth((current) => current === next ? current : next);
    };
    const observer = new ResizeObserver(syncBaseWidth);
    observer.observe(viewport);
    syncBaseWidth();
    return () => observer.disconnect();
  }, [showDrawingViewport]);
  useLayoutEffect(() => {
    const target = drawingZoom.scroll;
    const viewport = drawingViewportRef.current;
    if (!target || !viewport) return;
    viewport.scrollLeft = target.left;
    viewport.scrollTop = target.top;
  }, [drawingZoom]);
  const closePreview = useCallback(() => {
    setPreviewRecordId(null);
    setPreviewAnchor(null);
  }, []);
  const closeRowContextMenu = useCallback(() => {
    setRowContextMenu(null);
  }, []);

  const refreshRun = useCallback(async (runId: string) => {
    const requestSeq = mutationSeqRef.current;
    const response = await fetch(apiUrl(`/api/runs/${runId}`), { cache: 'no-store' });
    await requireOk(response);
    const next = await response.json() as ScanRun;
    if (activeRunIdRef.current === runId && mutationSeqRef.current === requestSeq) {
      setRun((current) => {
        if (!current || current.id !== next.id) return next;
        const localById = new Map(current.records.map((item) => [item.id, item]));
        return {
          ...next,
          records: next.records.map((incoming) => {
            const local = localById.get(incoming.id);
            if (local && (local.crop_version ?? 0) > (incoming.crop_version ?? 0)) {
              return {
                ...incoming,
                effective_bbox: local.effective_bbox,
                user_override: local.user_override,
                crop_version: local.crop_version,
                crop_history_count: local.crop_history_count,
                crop_history_index: local.crop_history_index,
                updated_at: local.updated_at,
              };
            }
            return incoming;
          }),
        };
      });
      setViewPage((current) => current || next.current_page || 1);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const parsePointer = (): ActiveRunPointer | null => {
      try {
        const value = JSON.parse(window.localStorage.getItem(ACTIVE_RUN_STORAGE_KEY) ?? 'null') as ActiveRunPointer | null;
        return value?.run_id && value.backend_instance_id ? value : null;
      } catch {
        window.localStorage.removeItem(ACTIVE_RUN_STORAGE_KEY);
        return null;
      }
    };
    const pointer = parsePointer();
    activeRunIdRef.current = pointer?.run_id ?? null;

    const restore = async () => {
      let delay = 500;
      while (!cancelled) {
        try {
          const healthResponse = await fetch(apiUrl('/api/health'), { cache: 'no-store' });
          if (!healthResponse.ok) throw new Error(`health: ${healthResponse.status}`);
          const health = await healthResponse.json() as { backend_instance_id: string };
          if (cancelled) return;
          if (!pointer) {
            setIsRestoring(false);
            return;
          }
          if (pointer.backend_instance_id !== health.backend_instance_id) {
            window.localStorage.setItem(ACTIVE_RUN_STORAGE_KEY, JSON.stringify({
              ...pointer, backend_instance_id: health.backend_instance_id,
            }));
          }
          try {
            await refreshRun(pointer.run_id);
            if (!cancelled) setIsRestoring(false);
            return;
          } catch (restoreError) {
            const status = restoreError instanceof UiError ? restoreError.status : undefined;
            if (status === 404 || status === 410) {
              window.localStorage.removeItem(ACTIVE_RUN_STORAGE_KEY);
              activeRunIdRef.current = null;
              setRun(null);
              setSelectedId(null);
              setIsRestoring(false);
              return;
            }
            throw restoreError;
          }
        } catch {
          if (!pointer) {
            if (!cancelled) setIsRestoring(false);
            return;
          }
          await new Promise((resolve) => window.setTimeout(resolve, delay));
          delay = Math.min(delay * 2, 8000);
        }
      }
    };
    void restore();
    return () => { cancelled = true; };
  }, [refreshRun]);

  useEffect(() => {
    if (isRestoring || !run || run.status === 'interrupted' || run.status === 'cancelled') return;
    const extractionActive = run.records.some((record) => record.extraction_status === 'queued' || record.extraction_status === 'processing');
    const refinementActive = run.progress.pages.some((page) => page.active_refinements?.length);
    if ((run.status === 'completed' || run.status === 'partial_failed' || run.status === 'failed') && !extractionActive && !refinementActive && !run.progress.stage1_pending) return;
    let cancelled = false;
    let timer = 0;
    let delay = 900;
    const poll = async () => {
      try {
        await refreshRun(run.id);
        delay = 900;
      } catch (pollError) {
        if (activeRunIdRef.current !== run.id) return;
        const status = pollError instanceof UiError ? pollError.status : undefined;
        if (status === 404 || status === 410) {
          window.localStorage.removeItem(ACTIVE_RUN_STORAGE_KEY);
          activeRunIdRef.current = null;
          setRun(null);
          setSelectedId(null);
          return;
        }
        delay = Math.min(delay * 2, 8000);
      }
      if (!cancelled) timer = window.setTimeout(() => void poll(), delay);
    };
    timer = window.setTimeout(() => void poll(), delay);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [isRestoring, refreshRun, run]);

  const uploadPdf = async (file?: File) => {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      setError('請選擇 PDF 檔案');
      return;
    }
    setUploading(true);
    setError('');
    closePreview();
    closeRowContextMenu();
    setAuditMode(false);
    setHoveredAuditId(null);
    lockedAuditIdRef.current = null;
    setLockedAuditId(null);
    setAuditDraft(null);
    setAuditError('');
    setSelectedId(null);
    setPageFrameRequested(false);
    resetDrawingZoom();
    setViewMode('page');
    try {
      const body = new FormData();
      body.append('pdf', file);
      const response = await fetch(apiUrl('/api/runs'), { method: 'POST', body });
      await requireOk(response);
      const created = await response.json() as { run_id: string; backend_instance_id: string };
      const pointer: ActiveRunPointer = { run_id: created.run_id, backend_instance_id: created.backend_instance_id };
      if (activeRunIdRef.current !== created.run_id) {
        setManualPendingRecords([]);
        manualEditsRef.current = {};
        setRetryingId(null);
      }
      setManualDrawMode(null);
      activeRunIdRef.current = created.run_id;
      window.localStorage.setItem(ACTIVE_RUN_STORAGE_KEY, JSON.stringify(pointer));
      setViewPage(1);
      setRun(null);
      setIsRestoring(false);
      await refreshRun(created.run_id);
    } catch (uploadError) {
      setError(uiErrorMessage(uploadError, 'PDF 上傳失敗'));
    } finally {
      setUploading(false);
    }
  };

  const cancelRun = async () => {
    if (!run || cancelling || run.status === 'cancelling') return;
    const runId = run.id;
    setCancelling(true);
    setError('');
    try {
      const response = await fetch(apiUrl(`/api/runs/${runId}/cancel`), { method: 'POST' });
      await requireOk(response);
      await refreshRun(runId);
    } catch (cancelError) {
      if (activeRunIdRef.current === runId) setError(uiErrorMessage(cancelError, '取消任務失敗'));
    } finally {
      setCancelling(false);
    }
  };

  const resumeRun = async () => {
    if (!run) return;
    const runId = run.id;
    setError('');
    try {
      const response = await fetch(apiUrl(`/api/runs/${runId}/resume`), { method: 'POST' });
      await requireOk(response);
      await refreshRun(runId);
    } catch (resumeError) {
      if (activeRunIdRef.current === runId) setError(uiErrorMessage(resumeError, '無法繼續處理'));
    }
  };

  const updateRecordField = async (recordId: string, field: EditableField, value: string) => {
    if (!run) return;
    if (manualPendingRecords.some((record) => record.id === recordId)) {
      manualEditsRef.current[recordId] = { ...manualEditsRef.current[recordId], [field]: value || null };
      setManualPendingRecords((current) => current.map((record) => record.id === recordId ? {
        ...record,
        [field]: value || null,
        user_edited_fields: [...new Set([...(record.user_edited_fields ?? []), field])],
      } : record));
      return;
    }
    const response = await fetch(apiUrl(`/api/runs/${run.id}/records/${recordId}`), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ field, value: value === '' ? null : value }),
    });
    await requireOk(response);
    const updated = await response.json() as InspectionRecord;
    if (activeRunIdRef.current !== run.id) return;
    mutationSeqRef.current += 1;
    setRun((current) => current?.id === run.id ? {
      ...current,
      records: mergeRecordUpdate(current.records, updated),
    } : current);
  };

  const updateMetadata = async (field: 'project' | 'revision' | 'author' | 'drawing_date', value: string) => {
    if (!run) return;
    const response = await fetch(apiUrl(`/api/runs/${run.id}/metadata`), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ field, value: value === '' ? null : value }),
    });
    await requireOk(response);
    setRun((current) => current ? {
      ...current,
      [field]: value || null,
      records: current.records.map((record) => ({ ...record, [field]: value || null })),
    } : current);
  };

  const deleteRecord = useCallback(async (record: InspectionRecord) => {
    if (!run || deletingRecordId) return;
    const runId = run.id;
    setDeletingRecordId(record.id);
    setEditError('');
    mutationSeqRef.current += 1;
    try {
      const response = await fetch(apiUrl(`/api/runs/${runId}/records/${record.id}`), {
        method: 'DELETE',
      });
      await requireOk(response);
      if (activeRunIdRef.current !== runId) return;
      mutationSeqRef.current += 1;
      setRowContextMenu(null);
      setRun((current) => current && current.id === runId ? {
        ...current,
        records: current.records.filter((item) => item.id !== record.id),
      } : current);
      if (selectedId === record.id) {
        setSelectedId(null);
        setPageFrameRequested(false);
        resetDrawingZoom();
      }
      if (previewRecordId === record.id) closePreview();
      if (hoveredAuditId === record.id) setHoveredAuditId(null);
      if (lockedAuditIdRef.current === record.id) {
        lockedAuditIdRef.current = null;
        setLockedAuditId(null);
      }
      setAuditDraft((current) => current?.recordId === record.id ? null : current);
      void refreshRun(runId).catch(() => undefined);
    } catch (deleteError) {
      const status = deleteError instanceof UiError ? deleteError.status : undefined;
      setRowContextMenu(null);
      if (status === 404 && activeRunIdRef.current === runId) {
        mutationSeqRef.current += 1;
        void refreshRun(runId).catch(() => undefined);
      }
      setEditError(uiErrorMessage(deleteError, '刪除檢驗記錄失敗'));
    } finally {
      setDeletingRecordId((current) => current === record.id ? null : current);
    }
  }, [closePreview, deletingRecordId, hoveredAuditId, previewRecordId, refreshRun, resetDrawingZoom, run, selectedId]);

  const exportExcel = async () => {
    if (!run || exporting) return;
    setExporting(true);
    setEditError('');
    try {
      const response = await fetch(apiUrl(`/api/runs/${run.id}/export.xlsx`));
      await requireOk(response);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      const stem = run.pdf_name.replace(/\.pdf$/i, '').replace(/[^\w.-]+/g, '_').replace(/^[._]+|[._]+$/g, '') || 'inspection';
      anchor.download = `${stem}_inspection.xlsx`;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (exportError) {
      setEditError(uiErrorMessage(exportError, 'Excel 匯出失敗'));
    } finally {
      setExporting(false);
    }
  };

  const exportImages = async () => {
    if (!run || exportingImages) return;
    setExportingImages(true);
    setEditError('');
    try {
      const response = await fetch(apiUrl(`/api/runs/${run.id}/export-images.zip`));
      await requireOk(response);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      const stem = run.pdf_name.replace(/\.pdf$/i, '').replace(/[^\w.-]+/g, '_').replace(/^[._]+|[._]+$/g, '') || 'inspection';
      anchor.download = `${stem}_images.zip`;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (exportError) {
      setEditError(uiErrorMessage(exportError, '圖片包匯出失敗'));
    } finally {
      setExportingImages(false);
    }
  };

  const activeRecord = useMemo(() => {
    if (!run?.records.length) return null;
    if (selectedId) return run.records.find((record) => record.id === selectedId) ?? null;
    return [...run.records].sort((a, b) => b.sequence - a.sequence)[0];
  }, [run, selectedId]);
  const selectedRecord = useMemo(
    () => selectedId ? run?.records.find((record) => record.id === selectedId) ?? null : null,
    [run, selectedId],
  );
  const previewRecord = useMemo(
    () => previewRecordId ? run?.records.find((record) => record.id === previewRecordId) ?? null : null,
    [run, previewRecordId],
  );

  const documentRecord = useMemo(() => {
    const fromRecord = run?.records.find((record) => record.project || record.revision || record.author || record.drawing_date);
    if (fromRecord) return fromRecord;
    return run ? {
      project: run.project ?? null,
      revision: run.revision ?? null,
      author: run.author ?? null,
      drawing_date: run.drawing_date ?? null,
    } : null;
  }, [run]);

  const rowContextEntry = useMemo(() => {
    if (!rowContextMenu || !run || auditMode) return null;
    const rowIndex = run.records.findIndex((item) => item.id === rowContextMenu.recordId);
    if (rowIndex < 0) return null;
    return {
      x: rowContextMenu.x,
      y: rowContextMenu.y,
      rowNumber: rowIndex + 1,
      record: run.records[rowIndex],
    };
  }, [auditMode, rowContextMenu, run]);

  const rowContextMenuItems = useMemo<RowContextMenuItem[]>(() => {
    if (!rowContextEntry) return [];
    const { record } = rowContextEntry;
    const isDeleting = deletingRecordId === record.id;
    return [
      {
        id: 'delete-row',
        label: isDeleting ? '正在刪除…' : '一鍵刪除該行',
        danger: true,
        disabled: Boolean(deletingRecordId),
        onSelect: () => deleteRecord(record),
      },
    ];
  }, [deleteRecord, deletingRecordId, rowContextEntry]);

  const progressPage = run?.progress.pages.find((page) => page.page_index === viewPage) ?? null;
  const currentPage = viewPage || run?.current_page || 1;
  const activeStage1Module = viewModule && progressPage
    ? progressPage.stage1_modules[viewModule - 1] ?? null
    : null;

  const saveRecord = useCallback(async (record: InspectionRecord, bbox: Box): Promise<InspectionRecord | null> => {
    if (!run) return null;
    const runId = run.id;
    setEditError('');
    mutationSeqRef.current += 1;
    const response = await fetch(apiUrl(`/api/runs/${runId}/records/${record.id}/crop`), {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bbox }),
    });
    await requireOk(response);
    const updated = await response.json() as InspectionRecord;
    if (activeRunIdRef.current !== runId) return null;
    mutationSeqRef.current += 1;
    setRun((current) => current && current.id === runId ? {
      ...current,
      records: current.records.map((item) => item.id === updated.id ? updated : item),
    } : current);
    return updated;
  }, [run]);

  const switchCropHistory = useCallback(async (record: InspectionRecord, targetIndex: number) => {
    if (!run || switchingCrop) return;
    const runId = run.id;
    setSwitchingCrop(true);
    if (auditMode) setAuditError('');
    else setEditError('');
    mutationSeqRef.current += 1;
    try {
      const response = await fetch(
        apiUrl(`/api/runs/${runId}/records/${record.id}/crop/history`),
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ index: targetIndex }),
        },
      );
      await requireOk(response);
      const updated = await response.json() as InspectionRecord;
      if (activeRunIdRef.current !== runId) return;
      mutationSeqRef.current += 1;
      setRun((current) => current && current.id === runId ? {
        ...current,
        records: current.records.map((item) => item.id === updated.id ? updated : item),
      } : current);
      if (auditMode) {
        setAuditDraft((current) =>
          lockedAuditIdRef.current === updated.id || current?.recordId === updated.id
            ? { recordId: updated.id, bbox: updated.effective_bbox }
            : current,
        );
      }
    } catch (switchError) {
      const message = uiErrorMessage(switchError, '切換框選歷史失敗，請再試一次');
      if (auditMode) setAuditError(message);
      else setEditError(message);
    } finally {
      setSwitchingCrop(false);
    }
  }, [auditMode, run, switchingCrop]);

  const selectRecord = (record: InspectionRecord, mode: ViewMode = 'page', fromTable = false) => {
    closePreview();
    setSelectedId(record.id);
    setPageFrameRequested(fromTable);
    resetDrawingZoom();
    setViewPage(record.page_index);
    setViewModule(record.module_index || null);
    setViewMode(mode);
  };

  const changePage = (requested: number) => {
    if (!run || !Number.isFinite(requested)) return;
    setManualDrawMode(null);
    const next = Math.max(1, Math.min(run.total_pages || 1, Math.round(requested)));
    closePreview();
    closeRowContextMenu();
    setHoveredAuditId(null);
    lockedAuditIdRef.current = null;
    setLockedAuditId(null);
    setAuditDraft(null);
    setAuditError('');
    setSelectedId(null);
    setPageFrameRequested(false);
    resetDrawingZoom();
    setViewModule(null);
    setViewPage(next);
    setViewMode('page');
  };

  const moduleOrigin = activeStage1Module?.bbox_pixels ?? null;
  const moduleWidth = moduleOrigin ? Math.max(1, moduleOrigin[2] - moduleOrigin[0]) : 1;
  const moduleHeight = moduleOrigin ? Math.max(1, moduleOrigin[3] - moduleOrigin[1]) : 1;
  const pageRefiningFrames: RefiningFrame[] = (progressPage?.active_refinements ?? []).map((item) => ({
    key: item.candidate_key,
    box: item.bbox,
    faiNumber: item.fai_number,
    roundNumber: item.round_number,
  }));
  const moduleRefiningFrames: RefiningFrame[] = moduleOrigin
    ? (progressPage?.active_refinements ?? [])
        .filter((item) => item.module_index === viewModule)
        .map((item) => ({
          key: item.candidate_key,
          box: [
            item.bbox[0] - moduleOrigin[0], item.bbox[1] - moduleOrigin[1],
            item.bbox[2] - moduleOrigin[0], item.bbox[3] - moduleOrigin[1],
          ] as Box,
          faiNumber: item.fai_number,
          roundNumber: item.round_number,
        }))
    : [];
  const overviewModuleOverlays: Overlay[] = progressPage?.stage1_modules.map((module, index) => ({
    key: `overview-module-${index + 1}`,
    box: module.bbox_pixels,
    label: `MODULE ${index + 1}`,
    hitboxOnly: true,
    onClick: () => {
      closePreview();
      setSelectedId(null);
      setPageFrameRequested(false);
      resetDrawingZoom();
      setViewModule(index + 1);
      setViewMode('module');
    },
  })).sort((a, b) =>
    ((b.box[2] - b.box[0]) * (b.box[3] - b.box[1])) -
    ((a.box[2] - a.box[0]) * (a.box[3] - a.box[1]))
  ) ?? [];
  const moduleRecords = run?.records.filter((record) =>
    record.page_index === currentPage && record.module_index === viewModule,
  ) ?? [];
  const moduleOverlays: Overlay[] = moduleOrigin
    ? moduleRecords.filter((record) => record.id !== selectedId).map((record) => {
        const localBox: Box = [
          record.effective_bbox[0] - moduleOrigin[0], record.effective_bbox[1] - moduleOrigin[1],
          record.effective_bbox[2] - moduleOrigin[0], record.effective_bbox[3] - moduleOrigin[1],
        ];
        return {
          key: record.id,
          box: localBox,
          label: `FAI ${record.fai ?? '—'}`,
          onClick: () => selectRecord(record, 'module'),
        };
      })
    : [];
  const pageManualPendingRecords = manualPendingRecords.filter((record) => record.page_index === currentPage);
  const auditPageRecords = run?.records.filter((record) => record.page_index === currentPage &&
    !pageManualPendingRecords.some((pending) => pending.candidate_key === record.candidate_key)) ?? [];
  const auditDisplayRecords = [...auditPageRecords, ...pageManualPendingRecords];
  const hoveredAuditRecord = auditDisplayRecords.find((record) => record.id === hoveredAuditId) ?? null;
  const lockedAuditRecord = auditDisplayRecords.find((record) => record.id === lockedAuditId) ?? null;
  const auditSelectorModuleIndex = lockedAuditRecord?.module_index || viewModule;
  const auditSelectorRecords = auditSelectorModuleIndex
    ? auditDisplayRecords.filter((record) => record.module_index === auditSelectorModuleIndex)
    : [];
  const lockedManualPendingRecord = manualPendingRecords.find((record) => record.id === lockedAuditRecord?.id) ?? null;
  const activeAuditRecord = auditMode ? hoveredAuditRecord ?? lockedAuditRecord : null;
  const activeAuditBox = activeAuditRecord
    ? auditDraft?.recordId === activeAuditRecord.id ? auditDraft.bbox : activeAuditRecord.effective_bbox
    : null;
  const lockedAuditBox = lockedAuditRecord
    ? auditDraft?.recordId === lockedAuditRecord.id ? auditDraft.bbox : lockedAuditRecord.effective_bbox
    : null;
  const auditOverlays: Overlay[] = auditMode ? auditDisplayRecords.map<Overlay>((record) => ({
    key: `audit-${record.id}`,
    box: record.effective_bbox,
    point: record.marker_bbox
      ? [(record.marker_bbox[0] + record.marker_bbox[2]) / 2, (record.marker_bbox[1] + record.marker_bbox[3]) / 2]
      : [(record.effective_bbox[0] + record.effective_bbox[2]) / 2, (record.effective_bbox[1] + record.effective_bbox[3]) / 2],
    kind: 'circle',
    label: record.fai ?? '—',
    // Keep the provisional hand-drawn marker black until its record is saved.
    selected: !pageManualPendingRecords.some((pending) => pending.id === record.id) && activeAuditRecord?.id === record.id,
    onMouseEnter: () => {
      setHoveredAuditId(record.id);
      setAuditError('');
    },
    onMouseLeave: () => setHoveredAuditId((current) => current === record.id ? null : current),
    onClick: () => {
      setLockedAuditId(record.id);
      setHoveredAuditId(null);
      setSelectedId(record.id);
      setPageFrameRequested(false);
      setAuditDraft({ recordId: record.id, bbox: record.effective_bbox });
      setAuditError('');
    },
  })) : [];
  const pendingComponentOverlay: Overlay[] = auditMode && moduleOrigin
    ? pageManualPendingRecords.filter((record) => record.module_index > 0 && record.module_index === viewModule).map((record) => ({
        key: `audit-${record.id}`,
        box: [
          record.effective_bbox[0] - moduleOrigin[0], record.effective_bbox[1] - moduleOrigin[1],
          record.effective_bbox[2] - moduleOrigin[0], record.effective_bbox[3] - moduleOrigin[1],
        ] as Box,
        point: [
          (record.effective_bbox[0] + record.effective_bbox[2]) / 2 - moduleOrigin[0],
          (record.effective_bbox[1] + record.effective_bbox[3]) / 2 - moduleOrigin[1],
        ] as [number, number],
        kind: 'circle' as const, label: '—', selected: false,
        onClick: () => { setLockedAuditId(record.id); setHoveredAuditId(null); },
      }))
    : [];
  const toggleAuditMode = () => {
    const entering = !auditMode;
    setManualDrawMode(null);
    closePreview();
    closeRowContextMenu();
    resetDrawingZoom();
    setViewMode('page');
    setViewModule(null);
    setPageFrameRequested(false);
    setHoveredAuditId(null);
    setAuditError('');
    if (entering) {
      const initialRecord = selectedRecord?.page_index === currentPage ? selectedRecord : null;
      lockedAuditIdRef.current = initialRecord?.id ?? null;
      setLockedAuditId(initialRecord?.id ?? null);
      setAuditDraft(initialRecord ? { recordId: initialRecord.id, bbox: initialRecord.effective_bbox } : null);
    } else {
      lockedAuditIdRef.current = null;
      setLockedAuditId(null);
      setAuditDraft(null);
    }
    setAuditMode(entering);
  };
  const saveAuditCrop = async (bbox: Box) => {
    const targetRecord = lockedAuditRecord ?? activeAuditRecord;
    if (!targetRecord) return;
    if (manualPendingRecords.some((record) => record.id === targetRecord.id)) {
      setAuditDraft({ recordId: targetRecord.id, bbox });
      setManualPendingRecords((current) => current.map((record) => record.id === targetRecord.id
        ? { ...record, effective_bbox: bbox, model_bbox: bbox }
        : record));
      return;
    }
    setAuditError('');
    const updated = await saveRecord(targetRecord, bbox);
    setAuditDraft({ recordId: targetRecord.id, bbox: updated?.effective_bbox ?? bbox });
  };
  const handleCropSaveError = (saveError: unknown) => {
    const message = uiErrorMessage(saveError, '截圖儲存失敗，請再試一次');
    if (auditMode) setAuditError(message);
    else setEditError(message);
  };

  const acceptManualRecord = (runId: string, updated: InspectionRecord, insert = false) => {
    if (activeRunIdRef.current !== runId) return;
    // Discard older snapshots, including polls started while the POST was pending.
    mutationSeqRef.current += 1;
    setRun((current) => current?.id === runId ? {
      ...current,
      records: mergeRecordUpdate(current.records, updated, insert),
    } : current);
  };

  const submitManualAuditBox = async (sourceBox: Box, source: 'page' | 'module', retryId?: string) => {
    if (!run) return;
    const retryRecord = retryId ? manualPendingRecords.find((record) => record.id === retryId) : null;
    const pageBox: Box = retryRecord
      ? sourceBox
      : source === 'module' && moduleOrigin
      ? [sourceBox[0] + moduleOrigin[0], sourceBox[1] + moduleOrigin[1], sourceBox[2] + moduleOrigin[0], sourceBox[3] + moduleOrigin[1]]
      : sourceBox;
    const bbox = pageBox.map(Math.round);
    if (!validManualBox(bbox)) {
      const message = `框選範圍太小，寬和高都須至少 ${MIN_MANUAL_EDGE} 像素，請重新框選。`;
      if (retryRecord) setAuditError(message);
      else setManualDrawError(message);
      return;
    }
    const pageWidth = progressPage?.page_width ?? 1;
    const pageHeight = progressPage?.page_height ?? 1;
    const tempId = retryRecord?.id ?? newManualKey();
    const carriedEdits = manualEditsRef.current[tempId] ?? {};
    const pending: InspectionRecord = retryRecord ? {
      ...retryRecord,
      model_bbox: pageBox,
      effective_bbox: pageBox,
      extraction_status: 'processing',
      extraction_error: null,
    } : {
      id: tempId, candidate_key: tempId, is_manual: true,
      sequence: Math.max(0, ...run.records.map((record) => record.sequence), ...manualPendingRecords.map((record) => record.sequence)) + 1,
      project: documentRecord?.project ?? null, revision: documentRecord?.revision ?? null,
      author: documentRecord?.author ?? null, drawing_date: documentRecord?.drawing_date ?? null,
      module: source === 'module' && viewModule ? `MODULE ${viewModule}` : null,
      module_index: source === 'module' ? viewModule ?? 0 : 0, page_index: currentPage,
      fai: null, spc: null, description: null, nominal: null, usl: null, lsl: null,
      hundred_percent: null, dc: null, points: null, page_width: pageWidth, page_height: pageHeight,
      model_bbox: pageBox, marker_bbox: null, effective_bbox: pageBox, user_override: false,
      crop_version: 0, crop_history_count: 1, crop_history_index: 0,
      crop_url: '', page_url: apiUrl(`/api/runs/${run.id}/pages/${currentPage}`), updated_at: new Date().toISOString(),
      extraction_status: 'processing', extraction_error: null,
      ...carriedEdits,
      user_edited_fields: Object.keys(carriedEdits),
    };
    manualEditsRef.current[tempId] = { ...carriedEdits };
    setManualPendingRecords((current) => retryRecord
      ? current.map((record) => record.id === tempId ? pending : record)
      : [...current, pending]);
    lockedAuditIdRef.current = tempId;
    setLockedAuditId(tempId);
    setHoveredAuditId(null);
    setAuditDraft({ recordId: tempId, bbox: pageBox });
    setAuditError('');
    setManualDrawMode(null);
    mutationSeqRef.current += 1;
    let saved = false;
    try {
      const response = await fetch(apiUrl(`/api/runs/${run.id}/pages/${currentPage}/audit/detect`), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bbox, module_index: pending.module_index || null, candidate_key: pending.candidate_key }),
      });
      await requireOk(response);
      const record = await response.json() as InspectionRecord;
      if (activeRunIdRef.current !== run.id || !manualEditsRef.current[tempId]) return;
      saved = true;
      acceptManualRecord(run.id, record, true);
      // Keep in-flight edits until acknowledged, including edits made during a PATCH.
      while (true) {
        const edits = manualEditsRef.current[tempId];
        const field = Object.keys(edits)[0] as EditableField | undefined;
        if (!field) break;
        const value = edits[field];
        const update = await fetch(apiUrl(`/api/runs/${run.id}/records/${record.id}`), {
          method: 'PATCH', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ field, value }),
        });
        await requireOk(update);
        const updated = await update.json() as InspectionRecord;
        if (activeRunIdRef.current !== run.id || !manualEditsRef.current[tempId]) return;
        acceptManualRecord(run.id, updated);
        if (manualEditsRef.current[tempId][field] === value) delete manualEditsRef.current[tempId][field];
      }
      delete manualEditsRef.current[tempId];
      setManualPendingRecords((current) => current.filter((item) => item.id !== tempId));
      setAuditDraft((current) => current?.recordId === tempId
        ? { recordId: record.id, bbox: record.effective_bbox }
        : current);
      if (lockedAuditIdRef.current === tempId) {
        lockedAuditIdRef.current = record.id;
        setLockedAuditId(record.id);
        setSelectedId(record.id);
        if (record.module_index > 0) setViewModule(record.module_index);
        else { setViewModule(null); setViewMode('page'); }
        setAuditError('');
      }
    } catch (detectError) {
      if (activeRunIdRef.current !== run.id) return;
      const message = uiErrorMessage(detectError, saved
        ? '已新增截圖，部分欄位未儲存，請重新送出。'
        : '無法確認選框是否已儲存，請重新送出。');
      setManualPendingRecords((current) => current.map((record) => record.id === tempId
        ? { ...record, extraction_status: 'failed', extraction_error: message }
        : record));
      if (lockedAuditIdRef.current === tempId) setAuditError(message);
    }
  };
  const retryManualExtraction = async (record: InspectionRecord) => {
    if (!run || retryingId === record.id) return;
    setRetryingId(record.id);
    setAuditError('');
    mutationSeqRef.current += 1;
    try {
      const response = await fetch(apiUrl(`/api/runs/${run.id}/records/${record.id}/extraction/retry`), {
        method: 'POST',
      });
      await requireOk(response);
      acceptManualRecord(run.id, await response.json() as InspectionRecord);
    } catch (retryError) {
      if (activeRunIdRef.current !== run.id) return;
      if (lockedAuditIdRef.current === record.id) {
        setAuditError(uiErrorMessage(retryError, '無法重新辨識，請稍後再試。'));
      }
      void refreshRun(run.id).catch(() => undefined);
    } finally {
      setRetryingId((current) => current === record.id ? null : current);
    }
  };
  const retryLockedRecord = lockedAuditRecord?.is_manual && activeAuditRecord?.id === lockedAuditRecord.id &&
    ['failed', 'needs_review'].includes(lockedAuditRecord.extraction_status)
    ? () => lockedManualPendingRecord
      ? void submitManualAuditBox(lockedManualPendingRecord.effective_bbox, 'page', lockedManualPendingRecord.id)
      : void retryManualExtraction(lockedAuditRecord)
    : undefined;
  const manualDrawControl = (scope: 'page' | 'module') => <>
    <button
      type="button"
      className={`audit-draw-toggle ${manualDrawMode === scope ? 'is-active' : ''}`}
      aria-pressed={manualDrawMode === scope}
      onClick={() => {
        setManualDrawError('');
        setManualDrawMode((mode) => mode === scope ? null : scope);
      }}
    >⌖ 在{scope === 'page' ? '整頁' : '部件'}圖上框選 FAI</button>
    {manualDrawMode === scope && manualDrawError &&
      <span className="audit-save-state has-error" role="alert">{manualDrawError}</span>}
  </>;
  const selectedModuleRecord = selectedRecord && selectedRecord.page_index === currentPage && selectedRecord.module_index === viewModule
    ? selectedRecord
    : null;
  const auditHistoryRecord = auditMode && lockedAuditRecord && !lockedManualPendingRecord
    ? lockedAuditRecord
    : null;
  const normalHistoryRecord = !auditMode
    ? viewMode === 'module'
      ? selectedModuleRecord
      : viewMode === 'page' && pageFrameRequested && selectedRecord?.page_index === currentPage
        ? selectedRecord
        : null
    : null;
  const moduleSelection = selectedModuleRecord && moduleOrigin
    ? clampBox([
        selectedModuleRecord.effective_bbox[0] - moduleOrigin[0],
        selectedModuleRecord.effective_bbox[1] - moduleOrigin[1],
        selectedModuleRecord.effective_bbox[2] - moduleOrigin[0],
        selectedModuleRecord.effective_bbox[3] - moduleOrigin[1],
      ], moduleWidth, moduleHeight)
    : null;

  const currentPageModuleCount = progressPage?.stage1_modules.length ?? 0;
  const currentPageCandidateCount = progressPage
    ? Object.values(progressPage.stage2_modules).reduce(
        (sum, module) => sum + module.valid_cluster_count,
        0,
      )
    : 0;
  const currentPageFailedModuleCount = progressPage
    ? Object.values(progressPage.stage2_modules).filter((module) => module.status && module.status !== 'ok').length
    : 0;
  const currentPageRefinedCount = run?.records.filter(
    (record) => record.page_index === currentPage && !record.is_manual,
  ).length ?? 0;
  const currentPagePercent = currentPageCandidateCount
    ? Math.min(100, Math.round((currentPageRefinedCount / currentPageCandidateCount) * 100))
    : 0;
  const isAuditComponentView = Boolean(
    auditMode &&
    viewMode === 'module' &&
    lockedAuditRecord &&
    activeAuditBox &&
    activeStage1Module?.crop_url &&
    moduleOrigin,
  );
  const isOverviewView = Boolean(!isAuditComponentView && viewMode === 'overview' && progressPage?.has_overview);
  const isDrawingZoomed = !isOverviewView && zoomScaleAt(drawingZoom.index) > 1 && drawingBaseWidth > 0;

  return (
    <main className="scan-page">
      <header className="scan-header">
        <div className="scan-brand-group">
          <Link className="brand" href="/" aria-label="Claw View"><span className="brand-mark" aria-hidden="true">CV</span><span>Claw View</span></Link>
          <Link className="back-home-link" href="/">← 主畫面</Link>
        </div>
        <div className="scan-progress" aria-live="polite">
          <div className="scan-run-state">
            <span className={`status-dot status-${run?.status ?? 'idle'}`} />
            {isRestoring ? <strong>正在恢復任務…</strong> : run ? (
              <>
                <strong>{RUN_STATUS_LABELS[run.status]}</strong>
                {run.status === 'queued' && run.queue_position != null
                  ? <span>{run.queue_position > 0 ? `前面還有 ${run.queue_position} 個任務` : '即將開始處理'}</span>
                  : <span>第 {run.current_page || 0}/{run.total_pages || '—'} 頁</span>}
                <span className="progress-file" title={run.pdf_name}>{run.pdf_name}</span>
              </>
            ) : <span>等待 PDF</span>}
          </div>
          {!isRestoring && run && <InspectionProgress run={run} />}
        </div>
        <div className="scan-header-actions">
          <button className={`audit-mode-toggle ${auditMode ? 'is-active' : ''}`} type="button" aria-pressed={auditMode} disabled={!run || uploading || isRestoring} onClick={toggleAuditMode}>{auditMode ? '退出審核模式' : '審核模式'}</button>
          {run && ['interrupted', 'cancelled', 'partial_failed', 'failed'].includes(run.status) &&
            <button className="upload-compact" type="button" disabled={uploading || isRestoring} onClick={() => void resumeRun()}>繼續處理</button>}
          {run && (['queued', 'rendering', 'processing', 'extracting', 'cancelling'].includes(run.status) ||
            ((run.status === 'completed' || run.status === 'partial_failed' || run.status === 'failed') && run.records.some((record) => record.extraction_status === 'queued' || record.extraction_status === 'processing'))) ?
            <button className="cancel-run-button" type="button" disabled={cancelling || run.status === 'cancelling' || uploading} onClick={() => void cancelRun()}>{cancelling || run.status === 'cancelling' ? '正在取消…' : '取消任務'}</button> :
            <button className="upload-compact" type="button" disabled={uploading || isRestoring} onClick={() => inputRef.current?.click()}>{uploading ? '上傳中…' : isRestoring ? '恢復中…' : '選擇 PDF'}</button>}
        </div>
        <input ref={inputRef} className="visually-hidden" type="file" accept="application/pdf,.pdf" onChange={(event: ChangeEvent<HTMLInputElement>) => void uploadPdf(event.target.files?.[0])} />
      </header>
      <section
        className="scan-workspace"
        style={{ gridTemplateColumns: `calc(${leftWidth}% - 4px) 8px minmax(0, 1fr)` }}
      >
        <aside className={`inspection-panel ${auditMode ? 'is-audit-mode' : ''}`}>
          <div className="inspection-metadata" aria-label="圖紙資料">
            <div><span>PROJECT</span><EditableCell value={documentRecord?.project} onSave={(value) => updateMetadata('project', value)} /></div>
            <div><span>REVISION</span><EditableCell value={documentRecord?.revision} onSave={(value) => updateMetadata('revision', value)} /></div>
            <div><span>AUTHOR</span><EditableCell value={documentRecord?.author} onSave={(value) => updateMetadata('author', value)} /></div>
            <div><span>DATE</span><EditableCell value={documentRecord?.drawing_date} onSave={(value) => updateMetadata('drawing_date', value)} /></div>
          </div>
          {auditMode ? (
            activeAuditRecord && activeAuditBox && run ? (
              <AuditPanel
                record={activeAuditRecord}
                pageImageUrl={apiUrl(`/api/runs/${run.id}/pages/${activeAuditRecord.page_index}`)}
                bbox={activeAuditBox}
                onUpdateField={(field, value) => updateRecordField(activeAuditRecord.id, field, value)}
                onRetry={retryLockedRecord}
                retrying={retryingId === activeAuditRecord.id}
                error={auditError}
              />
            ) : (
              <div className="audit-empty-state"><span className="audit-empty-mark">◎</span><strong>選擇一個 FAI 開始審核</strong><small>將游標移到右側圓圈上即可預覽，點選即可鎖定</small></div>
            )
          ) : <>
          <div className="panel-heading"><div><span className="panel-kicker">INSPECTION INDEX</span><h1>檢驗資訊</h1></div><span className="record-count">{run?.records.length ?? 0} 筆</span></div>
          <div className="inspection-table-wrap"><div className="inspection-table-scroll"><table className="inspection-table">
            <thead><tr><th>No.</th><th>Module</th><th>Page</th><th>FAI</th><th>SPC</th><th>Description</th><th>Nominal</th><th>USL</th><th>LSL</th><th>SPC截圖</th><th>100%</th><th>DC</th><th>Points</th></tr></thead>
            <tbody>
              {run?.records.map((record, index) => {
                const isAiFilling = record.extraction_status === 'processing';
                const fieldAiFilling = (field: EditableField, value: string | null) =>
                  isAiFilling && !value && !record.user_edited_fields?.includes(field);
                return (
                <tr key={record.id} className={`${selectedId === record.id ? 'is-selected ' : ''}${isAiFilling ? 'is-ai-filling' : ''}`} onClick={() => selectRecord(record, 'page', true)}>
                  <td
                    className={`row-no-cell ${rowContextEntry?.record.id === record.id ? 'is-context-open' : ''}`}
                    title="右鍵點擊可開啟操作選單"
                    onContextMenu={(event: ReactMouseEvent<HTMLTableCellElement>) => {
                      event.preventDefault();
                      event.stopPropagation();
                      selectRecord(record, 'page', true);
                      setRowContextMenu({ x: event.clientX, y: event.clientY, recordId: record.id });
                    }}
                  >{index + 1}</td>
                  <td><EditableCell value={record.module} onSave={(value) => updateRecordField(record.id, 'module', value)} /></td>
                  <td>page {record.page_index}</td>
                  <td className="fai-value"><EditableCell value={record.fai} aiFilling={fieldAiFilling('fai', record.fai)} onSave={(value) => updateRecordField(record.id, 'fai', value)} /></td>
                  <td><EditableCell value={record.spc} aiFilling={fieldAiFilling('spc', record.spc)} onSave={(value) => updateRecordField(record.id, 'spc', value)} /></td>
                  <td className="description-cell"><EditableCell value={record.description} aiFilling={fieldAiFilling('description', record.description)} onSave={(value) => updateRecordField(record.id, 'description', value)} /></td>
                  <td><EditableCell value={record.nominal} aiFilling={fieldAiFilling('nominal', record.nominal)} onSave={(value) => updateRecordField(record.id, 'nominal', value)} /></td>
                  <td><EditableCell value={record.usl} aiFilling={fieldAiFilling('usl', record.usl)} onSave={(value) => updateRecordField(record.id, 'usl', value)} /></td>
                  <td><EditableCell value={record.lsl} aiFilling={fieldAiFilling('lsl', record.lsl)} onSave={(value) => updateRecordField(record.id, 'lsl', value)} /></td>
                  <td className="thumbnail-cell">
                    <button
                      type="button"
                      className="thumbnail-trigger"
                      aria-label={`查看 FAI ${record.fai ?? '—'} 目前的完整截圖`}
                      onClick={(event) => {
                        event.stopPropagation();
                        selectRecord(record, 'page', true);
                        setPreviewRecordId(record.id);
                        setPreviewAnchor(event.currentTarget);
                      }}
                    >
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img src={`${apiUrl(record.crop_url)}?v=${record.crop_version}-${encodeURIComponent(record.updated_at)}`} alt={`FAI ${record.fai ?? ''} 截圖`} />
                    </button>
                  </td>
                  <td><EditableCell value={record.hundred_percent} aiFilling={fieldAiFilling('hundred_percent', record.hundred_percent)} onSave={(value) => updateRecordField(record.id, 'hundred_percent', value)} /></td>
                  <td><EditableCell value={record.dc} aiFilling={fieldAiFilling('dc', record.dc)} onSave={(value) => updateRecordField(record.id, 'dc', value)} /></td>
                  <td><EditableCell value={record.points} aiFilling={fieldAiFilling('points', record.points)} onSave={(value) => updateRecordField(record.id, 'points', value)} /></td>
                </tr>
                );
              })}
              {!run?.records.length && <tr className="empty-table-row"><td colSpan={13}>crop2_refined 完成後，結果會依 FAI 編號由小到大顯示在這裡</td></tr>}
            </tbody>
          </table></div><div className="inspection-table-actions"><span>{editError}</span><div className="inspection-table-action-buttons"><button type="button" className="export-secondary-button" disabled={!run?.records.length || exportingImages} onClick={() => void exportImages()}>{exportingImages ? '正在打包…' : '匯出全部圖片包'}</button><button type="button" disabled={!run?.records.length || exporting} onClick={() => void exportExcel()}>{exporting ? '正在匯出…' : '匯出 Excel'}</button></div></div></div>
          </>}
        </aside>

        <div
          className="resize-divider"
          role="separator"
          aria-label={auditMode ? '調整審核面板與圖紙寬度' : '調整表格與圖紙寬度'}
          aria-orientation="vertical"
          aria-valuemin={30}
          aria-valuemax={75}
          aria-valuenow={Math.round(leftWidth)}
          onPointerDown={(event: ReactPointerEvent<HTMLDivElement>) => {
            event.currentTarget.setPointerCapture(event.pointerId);
            resizeRef.current = { startX: event.clientX, startWidth: leftWidth };
          }}
          onPointerMove={(event: ReactPointerEvent<HTMLDivElement>) => {
            const start = resizeRef.current;
            const container = event.currentTarget.parentElement;
            if (!start || !container) return;
            const width = container.getBoundingClientRect().width;
            const next = start.startWidth + ((event.clientX - start.startX) / width) * 100;
            setLeftWidth(Math.max(30, Math.min(75, next)));
          }}
          onPointerUp={(event: ReactPointerEvent<HTMLDivElement>) => {
            resizeRef.current = null;
            event.currentTarget.releasePointerCapture(event.pointerId);
          }}
          onPointerCancel={() => { resizeRef.current = null; }}
        />

        <section className={`drawing-panel ${draggingFile ? 'is-file-dragging' : ''}`} onDragOver={(event: DragEvent<HTMLElement>) => { event.preventDefault(); setDraggingFile(true); }} onDragLeave={() => setDraggingFile(false)} onDrop={(event: DragEvent<HTMLElement>) => { event.preventDefault(); setDraggingFile(false); void uploadPdf(event.dataTransfer.files?.[0]); }}>
          <div className="drawing-toolbar">
            <div className="page-navigation">
              <span>{viewMode === 'overview' ? 'MODULE OVERVIEW' : viewMode === 'module' ? `MODULE ${viewModule}` : 'PDF PAGE'}</span>
              <button type="button" aria-label="上一頁" disabled={!run || currentPage <= 1} onClick={() => changePage(currentPage - 1)}>▲</button>
              <input
                aria-label="跳至頁碼"
                inputMode="numeric"
                value={run ? currentPage : ''}
                onChange={(event) => {
                  const typed = Number(event.target.value);
                  if (event.target.value && Number.isInteger(typed)) changePage(typed);
                }}
              />
              <strong>/ {run?.total_pages || '—'}</strong>
              <button type="button" aria-label="下一頁" disabled={!run || currentPage >= (run.total_pages || 1)} onClick={() => changePage(currentPage + 1)}>▼</button>
            </div>
            {run && <div className="progress-summary">
              <span>模組 <b>{currentPageModuleCount}</b></span>
              <span>FAI <b>{currentPageCandidateCount}</b></span>
              {currentPageFailedModuleCount > 0 && <span>辨識異常的模組 <b>{currentPageFailedModuleCount}</b>，請檢查記錄</span>}
              <span>REFINED <b>{currentPageRefinedCount}</b></span>
              <span>處理中的模組 <b>{run.current_module ? `${run.current_module}/${currentPageModuleCount || '—'}` : `—/${currentPageModuleCount || '—'}`}</b></span>
              <span className="progress-percent"><i style={{ width: `${currentPagePercent}%` }} /><b>{currentPagePercent}%</b></span>
              {!auditMode && <button type="button" onClick={() => { resetDrawingZoom(); setSelectedId(null); setPageFrameRequested(false); setViewModule(null); setViewMode('overview'); }}>查看部件全覽</button>}
              {viewMode !== 'page' && <button type="button" onClick={() => { resetDrawingZoom(); setViewMode('page'); }}>返回原圖</button>}
            </div>}
          </div>

          {isRestoring ? (
            <div className="viewer-message"><span className="loader-ring" /><strong>正在檢查後端並恢復掃描任務</strong></div>
          ) : !run ? (
            <button className="pdf-dropzone" type="button" onClick={() => inputRef.current?.click()}><span className="dropzone-symbol">＋</span><strong>拖曳 PDF 到這裡</strong><small>或從本機選擇工程圖紙</small></button>
          ) : run.status === 'queued' ? (
            <div className="viewer-message"><span className="loader-ring" /><strong>正在排隊</strong><span>{run.queue_position != null ? (run.queue_position > 0 ? `前面還有 ${run.queue_position} 個任務` : '輪到此任務時會自動開始處理') : '任務開始後會顯示 PDF 頁面'}</span></div>
          ) : (run.status === 'rendering' || run.status === 'processing') && !run.total_pages ? (
            <div className="viewer-message"><span className="loader-ring" /><strong>正在準備 PDF 頁面</strong><span>頁面產生後會自動顯示</span></div>
          ) : (
              <div className="drawing-body">
                <div ref={drawingViewportRef} className={`drawing-viewport ${isOverviewView ? 'is-overview' : 'zoom-scroll-viewport'}`}>
                  <div className={`drawing-stage ${isDrawingZoomed ? 'is-zoomed' : ''}`}>
                    {isAuditComponentView && lockedAuditRecord && activeAuditBox && activeStage1Module?.crop_url && moduleOrigin ? (
                      <InteractiveDrawing
                        key={`audit-component-${currentPage}-${viewModule}`}
                        imageUrl={apiUrl(activeStage1Module.crop_url)}
                        alt={`FAI ${lockedAuditRecord.fai ?? '—'} 所屬部件`}
                        coordinateWidth={moduleWidth}
                        coordinateHeight={moduleHeight}
                        selection={[
                          activeAuditBox[0] - moduleOrigin[0], activeAuditBox[1] - moduleOrigin[1],
                          activeAuditBox[2] - moduleOrigin[0], activeAuditBox[3] - moduleOrigin[1],
                        ]}
                        selectionLabel={`FAI ${lockedAuditRecord.fai ?? '—'}`}
                        syncSelection
                        overlays={pendingComponentOverlay}
                        onDraftChange={(local) => setAuditDraft({
                          recordId: lockedAuditRecord.id,
                          bbox: [
                            local[0] + moduleOrigin[0], local[1] + moduleOrigin[1],
                            local[2] + moduleOrigin[0], local[3] + moduleOrigin[1],
                          ],
                        })}
                        onSaveError={handleCropSaveError}
                        onSave={async (local) => { await saveAuditCrop([
                          local[0] + moduleOrigin[0], local[1] + moduleOrigin[1],
                          local[2] + moduleOrigin[0], local[3] + moduleOrigin[1],
                        ]); }}
                        drawMode={manualDrawMode === 'module'}
                        onDrawComplete={(box) => void submitManualAuditBox(box, 'module')}
                        zoomable
                        zoomIndex={drawingZoom.index}
                        baseWidth={drawingBaseWidth}
                        onZoomStep={handleDrawingZoomStep}
                      />
                    ) : isOverviewView && progressPage ? (
                      <InteractiveDrawing
                        key={`overview-${currentPage}`}
                        imageUrl={apiUrl(progressPage.overview_url)}
                        alt={`第 ${currentPage} 頁部件全覽`}
                        coordinateWidth={progressPage.page_width}
                        coordinateHeight={progressPage.page_height}
                        selection={null}
                        overlays={overviewModuleOverlays}
                        zoomable={false}
                      />
                    ) : viewMode === 'module' && activeStage1Module?.crop_url && moduleOrigin ? (
                      <InteractiveDrawing
                        key={`module-${viewPage}-${viewModule}-${selectedId ?? 'none'}`}
                        imageUrl={apiUrl(activeStage1Module.crop_url)}
                        alt={`模組 ${viewModule} 原始圖`}
                        coordinateWidth={moduleWidth}
                        coordinateHeight={moduleHeight}
                        selection={moduleSelection}
                        selectionLabel={selectedModuleRecord ? `FAI ${selectedModuleRecord.fai ?? '—'}` : undefined}
                        syncSelection
                        overlays={moduleOverlays}
                        refiningFrames={moduleRefiningFrames}
                        onSaveError={handleCropSaveError}
                        onSave={selectedModuleRecord && moduleSelection ? async (local) => { await saveRecord(selectedModuleRecord, [local[0] + moduleOrigin[0], local[1] + moduleOrigin[1], local[2] + moduleOrigin[0], local[3] + moduleOrigin[1]]); } : undefined}
                        zoomable
                        zoomIndex={drawingZoom.index}
                        baseWidth={drawingBaseWidth}
                        onZoomStep={handleDrawingZoomStep}
                      />
                    ) : (
                      <InteractiveDrawing
                        key={auditMode ? `audit-page-${currentPage}` : `page-${currentPage}-${viewMode}-${selectedId ?? 'none'}-${pageFrameRequested ? 'selected' : 'clean'}`}
                        imageUrl={apiUrl(`/api/runs/${run.id}/pages/${currentPage}`)}
                        alt={`PDF 第 ${currentPage} 頁`}
                        coordinateWidth={progressPage?.page_width ?? activeRecord?.page_width ?? 1}
                        coordinateHeight={progressPage?.page_height ?? activeRecord?.page_height ?? 1}
                        selection={auditMode && lockedAuditRecord ? lockedAuditBox : pageFrameRequested && selectedRecord?.page_index === currentPage ? selectedRecord.effective_bbox : null}
                        selectionLabel={auditMode && lockedAuditRecord ? `FAI ${lockedAuditRecord.fai ?? '—'}` : pageFrameRequested && selectedRecord?.page_index === currentPage ? `FAI ${selectedRecord.fai ?? '—'}` : undefined}
                        syncSelection
                        overlays={auditMode ? auditOverlays : []}
                        refiningFrames={auditMode ? [] : pageRefiningFrames}
                        onDraftChange={auditMode && lockedAuditRecord ? (box) => setAuditDraft({ recordId: lockedAuditRecord.id, bbox: box }) : undefined}
                        onSaveError={handleCropSaveError}
                        onSave={auditMode && lockedAuditRecord ? saveAuditCrop : pageFrameRequested && selectedRecord?.page_index === currentPage ? async (box) => { await saveRecord(selectedRecord, box); } : undefined}
                        drawMode={auditMode && manualDrawMode === 'page'}
                        onDrawComplete={auditMode ? (box) => void submitManualAuditBox(box, 'page') : undefined}
                        zoomable
                        zoomIndex={drawingZoom.index}
                        baseWidth={drawingBaseWidth}
                        onZoomStep={handleDrawingZoomStep}
                      />
                    )}
                  </div>
                </div>
                {isAuditComponentView && lockedAuditRecord && (
                  <div className="audit-right-controls">
                    <AuditFaiSelector records={auditSelectorRecords} selectedId={lockedAuditRecord.id} onSelect={(record) => {
                      setLockedAuditId(record.id); setHoveredAuditId(null); setSelectedId(record.id);
                      setAuditDraft({ recordId: record.id, bbox: record.effective_bbox });
                      resetDrawingZoom();
                      if (record.module_index > 0) setViewModule(record.module_index);
                      else { setViewModule(null); setViewMode('page'); }
                    }} />
                    {manualDrawControl('module')}
                    {auditHistoryRecord && (
                      <CropHistoryControls
                        count={auditHistoryRecord.crop_history_count}
                        index={auditHistoryRecord.crop_history_index}
                        busy={switchingCrop}
                        isModelSource={!auditHistoryRecord.user_override}
                        onSelect={(idx) => void switchCropHistory(auditHistoryRecord, idx)}
                      />
                    )}
                  </div>
                )}
                {auditMode && !isAuditComponentView && (
                  <div className="audit-right-controls">
                    {manualDrawControl('page')}
                    {auditHistoryRecord && (
                      <CropHistoryControls
                        count={auditHistoryRecord.crop_history_count}
                        index={auditHistoryRecord.crop_history_index}
                        busy={switchingCrop}
                        isModelSource={!auditHistoryRecord.user_override}
                        onSelect={(idx) => void switchCropHistory(auditHistoryRecord, idx)}
                      />
                    )}
                  </div>
                )}
                {normalHistoryRecord && normalHistoryRecord.crop_history_count > 1 && (
                  <div className="drawing-right-controls">
                    <CropHistoryControls
                      count={normalHistoryRecord.crop_history_count}
                      index={normalHistoryRecord.crop_history_index}
                      busy={switchingCrop}
                      isModelSource={!normalHistoryRecord.user_override}
                      onSelect={(idx) => void switchCropHistory(normalHistoryRecord, idx)}
                    />
                  </div>
                )}
              </div>
          )}
          {draggingFile && <div className="drop-overlay">放開即可開始掃描 PDF</div>}
          {error && <div className="scan-error">{error}</div>}
        </section>
      </section>
      {previewRecord && previewAnchor && (
        <CropPreview
          key={`${previewRecord.id}-${previewRecord.crop_version}`}
          record={previewRecord}
          anchor={previewAnchor}
          onClose={closePreview}
        />
      )}
      {rowContextEntry && (
        <RowContextMenu
          x={rowContextEntry.x}
          y={rowContextEntry.y}
          title={`No. ${rowContextEntry.rowNumber} · FAI ${rowContextEntry.record.fai ?? '—'}`}
          items={rowContextMenuItems}
          onClose={closeRowContextMenu}
        />
      )}
    </main>
  );
}
