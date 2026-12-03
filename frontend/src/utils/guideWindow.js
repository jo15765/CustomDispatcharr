
import { PX_PER_MS } from './guideUtils.js';

export const MS_PER_HOUR = 60 * 60 * 1000;
export const INITIAL_LOOKBACK_MS = 1 * MS_PER_HOUR;
export const INITIAL_FORWARD_MS = 24 * MS_PER_HOUR;
export const CHUNK_MS = 12 * MS_PER_HOUR;

export const KEEP_MS = 36 * MS_PER_HOUR;

export const PREFETCH_MARGIN_MS = CHUNK_MS / 2;

export function getInitialWindow(nowMs) {
  return {
    startMs: nowMs - INITIAL_LOOKBACK_MS,
    endMs: nowMs + INITIAL_FORWARD_MS,
  };
}

export function toIsoParam(ms) {
  return new Date(ms).toISOString();
}

export function appendWindowParams(params, startMs, endMs) {
  params.set('start', toIsoParam(startMs));
  params.set('end', toIsoParam(endMs));
  return params;
}

export function nextChunkForward(loadedEndMs) {
  return {
    startMs: loadedEndMs,
    endMs: loadedEndMs + CHUNK_MS,
  };
}

export function nextChunkBackward(loadedStartMs) {
  return {
    startMs: loadedStartMs - CHUNK_MS,
    endMs: loadedStartMs,
  };
}

export function shouldPrefetchForward(viewportEndMs, loadedEndMs) {
  return viewportEndMs >= loadedEndMs - PREFETCH_MARGIN_MS;
}

export function shouldPrefetchBackward(
  viewportStartMs,
  loadedStartMs,
  scrollLeft = 0,
  edgePx = 48
) {
  if (scrollLeft > edgePx) {
    return false;
  }
  return viewportStartMs <= loadedStartMs + PREFETCH_MARGIN_MS;
}

export function viewportTimeRange(
  timelineStartMs,
  scrollLeft,
  viewportWidthPx,
  pxPerMs = PX_PER_MS
) {
  const startMs = timelineStartMs + scrollLeft / pxPerMs;
  const widthMs = Math.max(0, viewportWidthPx) / pxPerMs;
  const endMs = startMs + widthMs;
  return {
    startMs,
    endMs,
    centerMs: startMs + widthMs / 2,
  };
}

export function mergeProgramsById(existing, incoming) {
  if (!incoming?.length) {
    return existing || [];
  }
  if (!existing?.length) {
    return [...incoming];
  }
  const map = new Map();
  for (const program of existing) {
    if (program?.id != null) {
      map.set(String(program.id), program);
    }
  }
  for (const program of incoming) {
    if (program?.id != null) {
      map.set(String(program.id), program);
    }
  }
  return Array.from(map.values());
}

export function timelineOriginScrollDeltaPx(
  oldStartMs,
  newStartMs,
  pxPerMs = PX_PER_MS
) {
  return (oldStartMs - newStartMs) * pxPerMs;
}

export function cullProgramsToKeepWindow(
  programs,
  viewportCenterMs,
  keepMs,
  loadedStartMs,
  loadedEndMs,
  toMs
) {
  const span = loadedEndMs - loadedStartMs;
  if (!(span > keepMs) || !programs?.length) {
    return {
      programs: programs || [],
      rangeStartMs: loadedStartMs,
      rangeEndMs: loadedEndMs,
      culled: false,
    };
  }

  const half = keepMs / 2;
  let keepStart = viewportCenterMs - half;
  let keepEnd = viewportCenterMs + half;

  if (keepStart < loadedStartMs) {
    keepStart = loadedStartMs;
    keepEnd = loadedStartMs + keepMs;
  } else if (keepEnd > loadedEndMs) {
    keepEnd = loadedEndMs;
    keepStart = loadedEndMs - keepMs;
  }

  const kept = [];
  for (const program of programs) {
    const pStart =
      program.startMs != null ? program.startMs : toMs(program.start_time);
    const pEnd =
      program.endMs != null ? program.endMs : toMs(program.end_time);

    if (pEnd > keepStart && pStart < keepEnd) {
      kept.push(program);
    }
  }

  return {
    programs: kept,
    rangeStartMs: keepStart,
    rangeEndMs: keepEnd,
    culled: kept.length !== programs.length || keepStart !== loadedStartMs || keepEnd !== loadedEndMs,
  };
}
