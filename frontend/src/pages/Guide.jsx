
import React, {
  useMemo,
  useState,
  useEffect,
  useLayoutEffect,
  useRef,
  useCallback,
  Suspense,
} from 'react';
import useChannelsStore from '../store/channels';
import useLogosStore from '../store/logos';
import useVideoStore from '../store/useVideoStore';
import useSettingsStore from '../store/settings';
import {
  ActionIcon,
  Badge,
  Box,
  Button,
  Flex,
  Group,
  LoadingOverlay,
  Paper,
  Select,
  Text,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core';
import { Clock, Search, X } from 'lucide-react';
import './guide.css';
import useEPGsStore from '../store/epgs';
import { useElementSize } from '@mantine/hooks';
import { List } from 'react-window';
import {
  buildChannelIdMap,
  calculateEarliestProgramStart,
  calculateEnd,
  calculateHourTimeline,
  calculateLatestProgramEnd,
  calculateNowPosition,
  calculateScrollPosition,
  calculateScrollPositionByTimeClick,
  calculateStart,
  CHANNEL_WIDTH,
  computeRowHeights,
  createRecording,
  createSeriesRule,
  fetchPrograms,
  fetchRules,
  filterGuideChannels,
  formatSeasonEpisode,
  formatTime,
  getGroupOptions,
  getProfileOptions,
  getRuleByProgram,
  HOUR_WIDTH,
  mapProgramsByChannel,
  mapRecordingsByProgramId,
  matchChannelByTvgId,
  MINUTE_BLOCK_WIDTH,
  MINUTE_INCREMENT,
  PROGRAM_GAP_PX,
  PROGRAM_HEIGHT,
  PX_PER_MS,
  calcProgressPct,
  sortChannels,
  evaluateSeriesRulesByTvgId,
} from '../utils/guideUtils';
import {
  KEEP_MS,
  appendWindowParams,
  cullProgramsToKeepWindow,
  getInitialWindow,
  mergeProgramsById,
  nextChunkBackward,
  nextChunkForward,
  shouldPrefetchBackward,
  shouldPrefetchForward,
  timelineOriginScrollDeltaPx,
  viewportTimeRange,
} from '../utils/guideWindow';
import API from '../api';
import { getShowVideoUrl } from '../utils/cards/RecordingCardUtils.js';
import {
  add,
  convertToMs,
  format,
  getNow,
  initializeTime,
  startOfDay,
  startOfHour,
  useDateTimeFormat,
} from '../utils/dateTimeUtils.js';
import GuideRow from '../components/GuideRow.jsx';
import HourTimeline from '../components/HourTimeline';
const ProgramRecordingModal = React.lazy(
  () => import('../components/forms/ProgramRecordingModal')
);
const SeriesRecordingModal = React.lazy(
  () => import('../components/forms/SeriesRecordingModal')
);
const ProgramDetailModal = React.lazy(
  () => import('../components/ProgramDetailModal')
);
import { showNotification } from '../utils/notificationUtils.js';
import ErrorBoundary from '../components/ErrorBoundary.jsx';
import useAuthStore from '../store/auth';
import { canManageDvr } from '../utils/dvrAccess';

const GUIDE_ROW_BATCH = 80;
const GUIDE_ROW_BUFFER = 24;

function channelIdsInSpan(channels, span) {
  if (!channels?.length) return [];
  const start = Math.max(0, (span?.startIndex ?? 0) - GUIDE_ROW_BUFFER);
  const end = Math.min(
    channels.length,
    (span?.stopIndex ?? 0) + 1 + GUIDE_ROW_BUFFER
  );
  const ids = [];
  for (
    let index = start;
    index < end && ids.length < GUIDE_ROW_BATCH;
    index += 1
  ) {
    const id = channels[index]?.id;
    if (id != null) ids.push(id);
  }
  return ids;
}

export default function TVChannelGuide({ startDate, endDate }) {
  const [isChannelsLoading, setIsChannelsLoading] = useState(false);
  const [allowAllGroups, setAllowAllGroups] = useState(true);
  const MAX_ALL_CHANNELS = 99999;

  const recordings = useChannelsStore((s) => s.recordings);
  const channelGroups = useChannelsStore((s) => s.channelGroups);
  const profiles = useChannelsStore((s) => s.profiles);
  const authUser = useAuthStore((s) => s.user);
  const canManage = canManageDvr(authUser);

  const enableLogoRendering = useLogosStore((s) => s.enableLogoRendering);
  useEffect(() => {
    enableLogoRendering();
  }, [enableLogoRendering]);

  const tvgsById = useEPGsStore((s) => s.tvgsById);
  const epgs = useEPGsStore((s) => s.epgs);

  const [programs, setPrograms] = useState([]);
  const [guideChannels, setGuideChannels] = useState([]);
  const [visibleSpan, setVisibleSpan] = useState({
    startIndex: 0,
    stopIndex: 36,
  });
  const [loadedProgramChannelIds, setLoadedProgramChannelIds] = useState(
    () => new Set()
  );
  const programTokensRef = useRef(new Set());
  const visibleSpanRef = useRef(visibleSpan);
  visibleSpanRef.current = visibleSpan;

  const [loadedRange, setLoadedRange] = useState(null);
  const loadedRangeRef = useRef(null);
  const programProfileRef = useRef(null);
  const extendInflightRef = useRef({ forward: false, backward: false });
  const windowEpochRef = useRef(0);
  const [now, setNow] = useState(getNow());
  const [selectedProgram, setSelectedProgram] = useState(null);
  const [selectedChannel, setSelectedChannel] = useState(null);
  const [recordingForProgram, setRecordingForProgram] = useState(null);
  const [recordChoiceOpen, setRecordChoiceOpen] = useState(false);
  const [recordChoiceProgram, setRecordChoiceProgram] = useState(null);
  const [recordChoiceChannel, setRecordChoiceChannel] = useState(null);
  const [existingRuleMode, setExistingRuleMode] = useState(null);
  const [existingRule, setExistingRule] = useState(null);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [rules, setRules] = useState([]);
  const [initialScrollComplete, setInitialScrollComplete] = useState(false);

  const [searchQuery, setSearchQuery] = useState('');
  const [selectedGroupId, setSelectedGroupId] = useState('all');
  const [selectedProfileId, setSelectedProfileId] = useState('all');

  const env_mode = useSettingsStore((s) => s.environment.env_mode);

  const guideRef = useRef(null);
  const timelineRef = useRef(null);
  const listRef = useRef(null);
  const tvGuideRef = useRef(null);
  const isSyncingScroll = useRef(false);
  const guideScrollLeftRef = useRef(0);
  const nowLineRef = useRef(null);
  const [settledScrollLeft, setSettledScrollLeft] = useState(0);
  const scrollDebounceRef = useRef(null);
  const {
    ref: guideContainerRef,
    width: guideWidth,
    height: guideHeight,
  } = useElementSize();

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const params = new URLSearchParams();
        const ids = await API.getAllChannelIds(params);
        if (cancelled) {
          return;
        }

        const total = Array.isArray(ids)
          ? ids.length
          : (ids?.length ?? ids?.count ?? 0);
        setAllowAllGroups(total <= MAX_ALL_CHANNELS);
      } catch (e) {

        console.error('Failed to get total channel IDs', e);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!allowAllGroups && selectedGroupId === 'all') {
      const firstGroup = Object.values(channelGroups).find(
        (g) => g?.hasChannels
      );
      if (firstGroup) {
        setSelectedGroupId(String(firstGroup.id));
      }
    }
  }, [allowAllGroups, channelGroups, selectedGroupId]);

  const groupRefetchKey = allowAllGroups ? 'all' : selectedGroupId;

  useEffect(() => {
    let cancelled = false;
    const loadGuideData = async () => {
      try {
        setIsChannelsLoading(true);
        const params = new URLSearchParams();

        if (!allowAllGroups) {
          const group =
            selectedGroupId !== 'all'
              ? channelGroups[Number(selectedGroupId)]
              : Object.values(channelGroups).find((g) => g?.hasChannels);
          if (group?.name) params.set('channel_group', group.name);
        }

        const profileParam =
          selectedProfileId && selectedProfileId !== 'all'
            ? String(selectedProfileId)
            : null;
        if (profileParam) {
          params.set('channel_profile_id', profileParam);
        }

        if (searchQuery && searchQuery.trim() !== '') {
          params.set('search', searchQuery.trim());
        }

        programProfileRef.current = profileParam;
        extendInflightRef.current = { forward: false, backward: false };
        const loadEpoch = ++windowEpochRef.current;
        const initialWindow = getInitialWindow(convertToMs(getNow()));
        programTokensRef.current = new Set();
        setLoadedProgramChannelIds(new Set());
        setPrograms([]);

        const channels = await API.getChannelsSummary(params);

        if (cancelled || windowEpochRef.current !== loadEpoch) return;

        setGuideChannels(sortChannels(channels || []));
        loadedRangeRef.current = initialWindow;
        setLoadedRange(initialWindow);
      } catch (e) {
        if (cancelled) return;
        console.error('Failed to load guide data:', e);
      } finally {
        if (!cancelled) {
          setIsChannelsLoading(false);
        }
      }
    };

    loadGuideData();
    return () => {
      cancelled = true;
    };

  }, [allowAllGroups, channelGroups, searchQuery, selectedProfileId, groupRefetchKey]);

  const filteredChannels = useMemo(() => {
    if (!guideChannels.length) return [];

    return filterGuideChannels(
      guideChannels,
      searchQuery,
      selectedGroupId,
      selectedProfileId,
      profiles
    );
  }, [
    searchQuery,
    selectedGroupId,
    selectedProfileId,
    guideChannels,
    profiles,
  ]);
  const filteredChannelsRef = useRef(filteredChannels);
  filteredChannelsRef.current = filteredChannels;

  useEffect(() => {
    const range = loadedRangeRef.current;
    if (!range || filteredChannels.length === 0) return;

    const epoch = windowEpochRef.current;
    const rangeKey = `${range.startMs}|${range.endMs}`;
    const ids = channelIdsInSpan(filteredChannels, visibleSpan).filter((id) => {
      const token = `${rangeKey}:${id}`;
      if (programTokensRef.current.has(token)) return false;
      programTokensRef.current.add(token);
      return true;
    });
    if (ids.length === 0) return;

    let active = true;
    let settled = false;
    const releaseTokens = () => {
      ids.forEach((id) => programTokensRef.current.delete(`${rangeKey}:${id}`));
    };

    (async () => {
      try {
        const params = new URLSearchParams();
        const profileParam = programProfileRef.current;
        if (profileParam) params.set('channel_profile_id', profileParam);
        appendWindowParams(params, range.startMs, range.endMs);
        params.set('channel_ids', ids.join(','));
        const incoming = await fetchPrograms(params);
        if (!active || windowEpochRef.current !== epoch) return;
        settled = true;
        setPrograms((prev) => mergeProgramsById(prev, incoming || []));
        setLoadedProgramChannelIds((prev) => {
          const next = new Set(prev);
          ids.forEach((id) => next.add(id));
          return next;
        });
      } catch (error) {
        if (active) console.error('Failed to load guide programs:', error);
      }
    })();

    return () => {
      active = false;
      if (!settled) releaseTokens();
    };
  }, [filteredChannels, visibleSpan, loadedRange]);

  const groupOptions = useMemo(() => {
    const opts = getGroupOptions(channelGroups, guideChannels);
    if (!allowAllGroups) {
      return opts.filter((o) => o.value !== 'all');
    }
    return opts;
  }, [channelGroups, guideChannels, allowAllGroups]);

  useEffect(() => {
    if (selectedGroupId === 'all') return;
    const stillVisible = groupOptions.some(
      (o) => o.value === String(selectedGroupId)
    );
    if (!stillVisible) {
      setSelectedGroupId('all');
    }
  }, [groupOptions, selectedGroupId]);

  const defaultStart = loadedRange
    ? initializeTime(loadedRange.startMs)
    : initializeTime(startDate || startOfDay(getNow()));
  const defaultEnd = loadedRange
    ? initializeTime(loadedRange.endMs)
    : endDate
      ? initializeTime(endDate)
      : add(defaultStart, 24, 'hour');

  const earliestProgramStart = useMemo(
    () => calculateEarliestProgramStart(programs, defaultStart),
    [programs, defaultStart]
  );

  const latestProgramEnd = useMemo(
    () => calculateLatestProgramEnd(programs, defaultEnd),
    [programs, defaultEnd]
  );

  const start = startOfHour(
    calculateStart(earliestProgramStart, defaultStart)
  );
  const end = calculateEnd(latestProgramEnd, defaultEnd);

  const timelineStartMs = useMemo(() => convertToMs(start), [start]);

  const channelIdByTvgId = useMemo(
    () => buildChannelIdMap(guideChannels, tvgsById, epgs),
    [guideChannels, tvgsById, epgs]
  );

  const channelById = useMemo(() => {
    const map = new Map();
    for (const ch of guideChannels) {
      if (ch && ch.id !== undefined && ch.id !== null) {
        map.set(ch.id, ch);
      }
    }
    return map;
  }, [guideChannels]);

  const programsByChannelId = useMemo(
    () => mapProgramsByChannel(programs, channelIdByTvgId),
    [programs, channelIdByTvgId, now]
  );

  const recordingsByProgramId = useMemo(
    () => mapRecordingsByProgramId(recordings),
    [recordings]
  );

  const rowHeights = useMemo(
    () => computeRowHeights(filteredChannels),
    [filteredChannels]
  );

  const getItemSize = useCallback(
    (index) => rowHeights[index] ?? PROGRAM_HEIGHT,
    [rowHeights]
  );

  const { timeFormat, dateFormat, dateYearFormat } = useDateTimeFormat();

  const formatDayLabel = useCallback(
    (time) => formatTime(time, dateFormat),
    [dateFormat]
  );

  const hourTimeline = useMemo(
    () => calculateHourTimeline(start, end, formatDayLabel),
    [start, end, formatDayLabel]
  );

  useLayoutEffect(() => {
    guideRef.current = listRef.current?.element ?? null;
  });

  useEffect(() => {
    const node = listRef.current?.element;
    if (!node) return undefined;

    const handleScroll = () => {
      if (isSyncingScroll.current) {
        return;
      }

      const { scrollLeft } = node;

      if (
        timelineRef.current &&
        timelineRef.current.scrollLeft !== scrollLeft
      ) {
        isSyncingScroll.current = true;
        timelineRef.current.scrollLeft = scrollLeft;
        guideScrollLeftRef.current = scrollLeft;
        updateNowLine();
        requestAnimationFrame(() => {
          isSyncingScroll.current = false;
        });
      } else if (scrollLeft !== guideScrollLeftRef.current) {

        guideScrollLeftRef.current = scrollLeft;
        updateNowLine();
      }
    };

    node.addEventListener('scroll', handleScroll, { passive: true });

    return () => {
      node.removeEventListener('scroll', handleScroll);
    };
  }, [filteredChannels.length]);

  useEffect(() => {
    const interval = setInterval(() => {
      setNow(getNow());
    }, 60000);
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    const handleVisibilityChange = () => {
      if (!document.hidden) {
        setNow(getNow());
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () =>
      document.removeEventListener('visibilitychange', handleVisibilityChange);
  }, []);

  const nowPosition = useMemo(
    () => calculateNowPosition(now, start, end),
    [now, start, end]
  );

  const timelineStartMsRef = useRef(timelineStartMs);
  timelineStartMsRef.current = timelineStartMs;

  const updateNowLine = useCallback(() => {
    if (nowLineRef.current) {
      const nowPx = (Date.now() - timelineStartMsRef.current) * PX_PER_MS;
      nowLineRef.current.style.left = `${Math.round(nowPx + CHANNEL_WIDTH - guideScrollLeftRef.current)}px`;
    }

    if (scrollDebounceRef.current) {
      clearTimeout(scrollDebounceRef.current);
    }
    scrollDebounceRef.current = setTimeout(() => {
      setSettledScrollLeft(guideScrollLeftRef.current);
    }, 150);
  }, []);

  useEffect(() => {
    const interval = setInterval(() => {
      const nowMs = Date.now();
      if (nowLineRef.current) {
        const nowPx = (nowMs - timelineStartMsRef.current) * PX_PER_MS;
        nowLineRef.current.style.left = `${Math.round(nowPx + CHANNEL_WIDTH - guideScrollLeftRef.current)}px`;
      }
      document.querySelectorAll('.guide-progress-fill').forEach((el) => {
        const startMs = Number(el.dataset.startMs);
        const endMs = Number(el.dataset.endMs);
        const durationMs = endMs - startMs;
        if (durationMs <= 0) return;
        el.style.transform = `scaleX(${calcProgressPct(nowMs, startMs, durationMs)})`;
      });
    }, 1000);
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    return () => {
      if (scrollDebounceRef.current) {
        clearTimeout(scrollDebounceRef.current);
      }
    };
  }, []);

  useEffect(() => {
    updateNowLine();
  }, [nowPosition, updateNowLine]);

  useEffect(() => {
    const tvGuide = tvGuideRef.current;

    if (!tvGuide) return undefined;

    const handleContainerWheel = (event) => {
      const guide = guideRef.current;
      const timeline = timelineRef.current;

      if (!guide) {
        return;
      }

      if (event.deltaX !== 0 || (event.shiftKey && event.deltaY !== 0)) {
        event.preventDefault();
        event.stopPropagation();

        const delta = event.deltaX !== 0 ? event.deltaX : event.deltaY;
        const newScrollLeft = guide.scrollLeft + delta;

        if (typeof guide.scrollTo === 'function') {
          guide.scrollTo({ left: newScrollLeft, behavior: 'auto' });
        } else {
          guide.scrollLeft = newScrollLeft;
        }

        if (timeline) {
          if (typeof timeline.scrollTo === 'function') {
            timeline.scrollTo({ left: newScrollLeft, behavior: 'auto' });
          } else {
            timeline.scrollLeft = newScrollLeft;
          }
        }

        guideScrollLeftRef.current = newScrollLeft;
        updateNowLine();
      }
    };

    tvGuide.addEventListener('wheel', handleContainerWheel, {
      passive: false,
      capture: true,
    });

    return () => {
      tvGuide.removeEventListener('wheel', handleContainerWheel, {
        capture: true,
      });
    };
  }, []);

  useEffect(() => {
    let rafId = null;
    let lastCheck = 0;

    const checkSync = (timestamp) => {

      if (timestamp - lastCheck > 100) {
        const guide = guideRef.current;
        const timeline = timelineRef.current;

        if (guide && timeline && guide.scrollLeft !== timeline.scrollLeft) {
          timeline.scrollLeft = guide.scrollLeft;
          guideScrollLeftRef.current = guide.scrollLeft;
          updateNowLine();
        }
        lastCheck = timestamp;
      }

      rafId = requestAnimationFrame(checkSync);
    };

    rafId = requestAnimationFrame(checkSync);

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
    };
  }, []);

  useEffect(() => {
    const tvGuide = tvGuideRef.current;
    if (!tvGuide) return;

    let lastTouchX = null;
    let isTouching = false;
    let rafId = null;
    let lastScrollLeft = 0;
    let stableFrames = 0;

    const syncScrollPositions = () => {
      const guide = guideRef.current;
      const timeline = timelineRef.current;

      if (!guide || !timeline) return false;

      const currentScroll = guide.scrollLeft;

      if (currentScroll !== lastScrollLeft) {
        timeline.scrollLeft = currentScroll;
        guideScrollLeftRef.current = currentScroll;
        updateNowLine();
        lastScrollLeft = currentScroll;
        stableFrames = 0;
        return true;
      } else {
        stableFrames++;
        return stableFrames < 10;
      }
    };

    const startPolling = () => {
      if (rafId) return;

      const poll = () => {
        const shouldContinue = isTouching || syncScrollPositions();

        if (shouldContinue) {
          rafId = requestAnimationFrame(poll);
        } else {
          rafId = null;
        }
      };

      rafId = requestAnimationFrame(poll);
    };

    const handleTouchStart = (e) => {
      if (e.touches.length === 1) {
        const guide = guideRef.current;
        if (guide) {
          lastTouchX = e.touches[0].clientX;
          lastScrollLeft = guide.scrollLeft;
          isTouching = true;
          stableFrames = 0;
          startPolling();
        }
      }
    };

    const handleTouchMove = (e) => {
      if (!isTouching || e.touches.length !== 1) return;
      const guide = guideRef.current;
      if (!guide) return;

      const touchX = e.touches[0].clientX;
      const deltaX = lastTouchX - touchX;
      lastTouchX = touchX;

      if (Math.abs(deltaX) > 0) {
        guide.scrollLeft += deltaX;
      }
    };

    const handleTouchEnd = () => {
      isTouching = false;
      lastTouchX = null;

    };

    tvGuide.addEventListener('touchstart', handleTouchStart, { passive: true });
    tvGuide.addEventListener('touchmove', handleTouchMove, { passive: false });
    tvGuide.addEventListener('touchend', handleTouchEnd, { passive: true });
    tvGuide.addEventListener('touchcancel', handleTouchEnd, { passive: true });

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      tvGuide.removeEventListener('touchstart', handleTouchStart);
      tvGuide.removeEventListener('touchmove', handleTouchMove);
      tvGuide.removeEventListener('touchend', handleTouchEnd);
      tvGuide.removeEventListener('touchcancel', handleTouchEnd);
    };
  }, []);

  const syncScrollLeft = useCallback((nextLeft, behavior = 'auto') => {
    const guideNode = guideRef.current;
    const timelineNode = timelineRef.current;

    isSyncingScroll.current = true;

    if (guideNode) {
      if (typeof guideNode.scrollTo === 'function') {
        guideNode.scrollTo({ left: nextLeft, behavior });
      } else {
        guideNode.scrollLeft = nextLeft;
      }
    }

    if (timelineNode) {
      if (typeof timelineNode.scrollTo === 'function') {
        timelineNode.scrollTo({ left: nextLeft, behavior });
      } else {
        timelineNode.scrollLeft = nextLeft;
      }
    }

    guideScrollLeftRef.current = nextLeft;
    updateNowLine();

    requestAnimationFrame(() => {
      isSyncingScroll.current = false;
    });
  }, []);

  const savedScrollLeftRef = useRef(null);

  useEffect(() => {
    if (filteredChannels.length === 0) {
      if (initialScrollComplete) {
        savedScrollLeftRef.current = guideScrollLeftRef.current;
      }
      setInitialScrollComplete(false);
    }
  }, [filteredChannels.length, initialScrollComplete]);

  useEffect(() => {
    if (programs.length > 0 && !initialScrollComplete && guideRef.current) {
      if (savedScrollLeftRef.current !== null) {

        syncScrollLeft(savedScrollLeftRef.current);
        savedScrollLeftRef.current = null;
      } else {

        syncScrollLeft(calculateScrollPosition(now, start));
      }
      setInitialScrollComplete(true);
    }
  }, [
    programs,
    start,
    now,
    initialScrollComplete,
    syncScrollLeft,
    filteredChannels.length,
  ]);

  const extendProgramWindow = useCallback(
    async (direction) => {
      const range = loadedRangeRef.current;
      if (!range || !initialScrollComplete) return;
      if (extendInflightRef.current[direction]) return;

      const chunk =
        direction === 'forward'
          ? nextChunkForward(range.endMs)
          : nextChunkBackward(range.startMs);

      const epoch = windowEpochRef.current;
      extendInflightRef.current[direction] = true;
      try {
        const params = new URLSearchParams();
        const profileParam = programProfileRef.current;
        if (profileParam) {
          params.set('channel_profile_id', profileParam);
        }
        const previousKey = `${range.startMs}|${range.endMs}`;
        const ids = channelIdsInSpan(
          filteredChannelsRef.current,
          visibleSpanRef.current
        ).filter((id) => programTokensRef.current.has(`${previousKey}:${id}`));
        appendWindowParams(params, chunk.startMs, chunk.endMs);
        if (ids.length > 0) params.set('channel_ids', ids.join(','));
        const incoming = ids.length > 0 ? await fetchPrograms(params) : [];

        if (windowEpochRef.current !== epoch) return;

        const currentRange = loadedRangeRef.current;
        if (!currentRange) return;

        const guideNode = guideRef.current;
        const viewportWidth = guideNode?.clientWidth || guideWidth || 0;

        let originDelta = 0;
        let cullDelta = 0;
        let finalRange = null;

        setPrograms((prev) => {
          const base = loadedRangeRef.current || currentRange;
          const nextRange =
            direction === 'forward'
              ? {
                  startMs: base.startMs,
                  endMs: Math.max(base.endMs, chunk.endMs),
                }
              : {
                  startMs: Math.min(base.startMs, chunk.startMs),
                  endMs: base.endMs,
                };

          const displayBefore = convertToMs(startOfHour(base.startMs));
          const displayAfter = convertToMs(startOfHour(nextRange.startMs));
          originDelta =
            direction === 'backward'
              ? timelineOriginScrollDeltaPx(
                  displayBefore,
                  displayAfter,
                  PX_PER_MS
                )
              : 0;

          const scrollForViewport =
            direction === 'backward'
              ? guideScrollLeftRef.current + originDelta
              : guideScrollLeftRef.current;
          const view = viewportTimeRange(
            displayAfter,
            Math.max(0, scrollForViewport),
            viewportWidth,
            PX_PER_MS
          );

          const withIncoming = mergeProgramsById(prev, incoming || []);
          const culled = cullProgramsToKeepWindow(
            withIncoming,
            view.centerMs,
            KEEP_MS,
            nextRange.startMs,
            nextRange.endMs,
            convertToMs
          );
          finalRange = {
            startMs: culled.rangeStartMs,
            endMs: culled.rangeEndMs,
          };
          cullDelta = timelineOriginScrollDeltaPx(
            displayAfter,
            convertToMs(startOfHour(finalRange.startMs)),
            PX_PER_MS
          );
          loadedRangeRef.current = finalRange;
          return culled.programs;
        });

        if (!finalRange) return;
        const nextKey = `${finalRange.startMs}|${finalRange.endMs}`;
        ids.forEach((id) => programTokensRef.current.add(`${nextKey}:${id}`));
        setLoadedRange(finalRange);

        const totalDelta = originDelta + cullDelta;
        if (totalDelta !== 0) {
          requestAnimationFrame(() => {
            if (windowEpochRef.current !== epoch) return;
            syncScrollLeft(
              Math.max(0, guideScrollLeftRef.current + totalDelta)
            );
          });
        }
      } catch (e) {
        console.error(`Failed to extend guide window (${direction}):`, e);
      } finally {
        extendInflightRef.current[direction] = false;
      }
    },
    [guideWidth, initialScrollComplete, syncScrollLeft]
  );

  useEffect(() => {
    if (!initialScrollComplete || !loadedRange) return;

    const range = loadedRangeRef.current || loadedRange;
    const guideNode = guideRef.current;
    const viewportWidth = guideNode?.clientWidth || guideWidth || 0;

    const scrollLeft = guideScrollLeftRef.current;
    const view = viewportTimeRange(
      timelineStartMs,
      scrollLeft,
      viewportWidth,
      PX_PER_MS
    );

    if (shouldPrefetchForward(view.endMs, range.endMs)) {
      extendProgramWindow('forward');
    }
    if (
      shouldPrefetchBackward(view.startMs, range.startMs, scrollLeft)
    ) {
      extendProgramWindow('backward');
    }
  }, [
    settledScrollLeft,
    loadedRange,
    timelineStartMs,
    guideWidth,
    initialScrollComplete,
    extendProgramWindow,
  ]);

  const findChannelByTvgId = useCallback(
    (tvgId) => matchChannelByTvgId(channelIdByTvgId, channelById, tvgId),
    [channelById, channelIdByTvgId]
  );

  const openRecordChoice = useCallback(
    async (program, channel) => {
      setRecordChoiceProgram(program);
      setRecordChoiceChannel(channel);
      setRecordChoiceOpen(true);
      try {
        const rules = await fetchRules();
        const tvgRecord = channel?.epg_data_id
          ? tvgsById[channel.epg_data_id]
          : null;
        const rule = getRuleByProgram(rules, program, tvgRecord?.epg_source);
        setExistingRuleMode(rule ? rule.mode : null);
        setExistingRule(rule || null);
      } catch (error) {
        console.warn('Failed to fetch series rules metadata', error);
      }

      setRecordingForProgram(recordingsByProgramId.get(program.id) || null);
    },
    [recordingsByProgramId, tvgsById]
  );

  const recordOne = useCallback(async (program, channel) => {
    if (!channel) {
      showNotification({
        title: 'Unable to schedule recording',
        message: 'No channel found for this program.',
        color: 'red.6',
      });
      return;
    }

    await createRecording({
      channel: `${channel.id}`,
      start_time: program.start_time,
      end_time: program.end_time,
      custom_properties: { program },
    });
    showNotification({ title: 'Recording scheduled' });
  }, []);

  const saveSeriesRule = useCallback(
    async (program, mode) => {
      const tvgRecord = recordChoiceChannel?.epg_data_id
        ? tvgsById[recordChoiceChannel.epg_data_id]
        : null;
      await createSeriesRule({
        tvg_id: program.tvg_id,
        mode,
        title: program.title,
        ...(tvgRecord?.epg_source
          ? { epg_source_id: tvgRecord.epg_source }
          : {}),
      });
      await evaluateSeriesRulesByTvgId(program.tvg_id);

      showNotification({
        title: mode === 'new' ? 'Record new episodes' : 'Record all episodes',
      });
    },
    [recordChoiceChannel, tvgsById]
  );

  const openRules = useCallback(async () => {
    setRulesOpen(true);
    try {
      const r = await fetchRules();
      setRules(r);
    } catch (error) {
      console.warn('Failed to load series rules', error);
    }
  }, []);

  const showVideo = useVideoStore((s) => s.showVideo);

  const handleLogoClick = useCallback(
    (channel, event) => {
      event.stopPropagation();

      showVideo(getShowVideoUrl(channel, env_mode), 'live', {
        name: channel.name,
      });
    },
    [env_mode, showVideo]
  );

  const handleProgramClick = useCallback(
    (program, channel, event) => {
      event.stopPropagation();
      setSelectedProgram(program);
      setSelectedChannel(channel || findChannelByTvgId(program.tvg_id));
      setRecordingForProgram(recordingsByProgramId.get(program.id) || null);
    },
    [findChannelByTvgId, recordingsByProgramId]
  );

  const handleCloseModal = useCallback(() => {
    setSelectedProgram(null);
    setSelectedChannel(null);
    setRecordingForProgram(null);
  }, []);

  const scrollToNow = useCallback(() => {
    const nowMs = convertToMs(now);
    const range = loadedRangeRef.current;
    const nowOutsideLoaded =
      nowPosition < 0 ||
      !range ||
      nowMs < range.startMs ||
      nowMs >= range.endMs;

    if (!nowOutsideLoaded) {
      syncScrollLeft(calculateScrollPosition(now, start), 'smooth');
      return;
    }

    (async () => {
      const epoch = ++windowEpochRef.current;
      extendInflightRef.current = { forward: false, backward: false };
      const initialWindow = getInitialWindow(nowMs);
      try {
        const params = new URLSearchParams();
        const profileParam = programProfileRef.current;
        if (profileParam) {
          params.set('channel_profile_id', profileParam);
        }
        appendWindowParams(
          params,
          initialWindow.startMs,
          initialWindow.endMs
        );
        const programData = await fetchPrograms(params);
        if (windowEpochRef.current !== epoch) return;

        loadedRangeRef.current = initialWindow;
        savedScrollLeftRef.current = null;
        setLoadedRange(initialWindow);
        setPrograms(programData || []);
        setInitialScrollComplete(false);
      } catch (e) {
        console.error('Failed to reload guide window around now:', e);
      }
    })();
  }, [now, nowPosition, start, syncScrollLeft]);

  const handleTimelineScroll = useCallback(() => {
    if (!timelineRef.current || isSyncingScroll.current) {
      return;
    }

    const nextLeft = timelineRef.current.scrollLeft;
    if (nextLeft === guideScrollLeftRef.current) {
      return;
    }

    guideScrollLeftRef.current = nextLeft;
    updateNowLine();

    isSyncingScroll.current = true;
    if (guideRef.current) {
      if (typeof guideRef.current.scrollTo === 'function') {
        guideRef.current.scrollTo({ left: nextLeft });
      } else {
        guideRef.current.scrollLeft = nextLeft;
      }
    }

    requestAnimationFrame(() => {
      isSyncingScroll.current = false;
    });
  }, []);

  const handleTimelineWheel = useCallback((event) => {
    if (!timelineRef.current) {
      return;
    }

    event.preventDefault();
    const scrollAmount = event.shiftKey ? 250 : 125;
    const delta = event.deltaY > 0 ? scrollAmount : -scrollAmount;
    timelineRef.current.scrollBy({ left: delta, behavior: 'smooth' });
  }, []);

  const handleTimeClick = useCallback(
    (clickedTime, event) => {
      syncScrollLeft(
        calculateScrollPositionByTimeClick(event, clickedTime, start),
        'smooth'
      );
    },
    [start, syncScrollLeft]
  );
  const renderProgram = useCallback(
    (program, channelStart = start, channel = null) => {
      const {
        programStart,
        programEnd,
        startMs: programStartMs,
        endMs: programEndMs,
        isLive,
        isPast,
      } = program;

      const startOffsetMinutes =
        (programStartMs - convertToMs(channelStart)) / 60000;
      const durationMinutes = (programEndMs - programStartMs) / 60000;
      const leftPx =
        (startOffsetMinutes / MINUTE_INCREMENT) * MINUTE_BLOCK_WIDTH;

      const widthPx =
        (durationMinutes / MINUTE_INCREMENT) * MINUTE_BLOCK_WIDTH -
        PROGRAM_GAP_PX * 2;

      const recording = recordingsByProgramId.get(program.id);

      const programStartInView = leftPx + PROGRAM_GAP_PX;
      const programEndInView = leftPx + PROGRAM_GAP_PX + widthPx;
      const viewportLeft = guideScrollLeftRef.current;
      const startsBeforeView = programStartInView < viewportLeft;
      const extendsIntoView = programEndInView > viewportLeft;

      let textOffsetLeft = 0;
      if (startsBeforeView && extendsIntoView) {
        const visibleStart = Math.max(viewportLeft - programStartInView, 0);
        const maxOffset = widthPx - 200;
        textOffsetLeft = Math.min(visibleStart, maxOffset);
      }

      const seasonEpisodeLabel = formatSeasonEpisode(
        program.season,
        program.episode
      );
      return (
        <Box
          className="guide-program-container"
          key={`${channel?.id || 'unknown'}-${program.id || `${program.tvg_id}-${program.start_time}`}`}
          style={{ cursor: 'pointer', zIndex: 5 }}
          pos="absolute"
          left={leftPx + PROGRAM_GAP_PX}
          top={0}
          w={widthPx}
          h={PROGRAM_HEIGHT - 4}
          onClick={(event) => handleProgramClick(program, channel, event)}
        >
          <Paper
            elevation={2}
            className={`guide-program ${isLive ? 'live' : isPast ? 'past' : 'not-live'}`}
            style={{
              overflow: 'hidden',
              flexDirection: 'column',
              justifyContent: 'flex-start',
              backgroundColor: isLive
                ? '#18181B'
                : isPast
                  ? '#27272A'
                  : '#2c5282',
            }}
            w={'100%'}
            h={'100%'}
            pos="relative"
            display={'flex'}
            p={8}
            c={isPast ? '#a0aec0' : '#fff'}
          >
            <Box
              style={{
                transform: `translateX(${textOffsetLeft}px)`,
                transition: 'transform 0.1s ease-out',
                display: 'flex',
                flexDirection: 'column',
                justifyContent:
                  program.sub_title || program.description
                    ? 'space-between'
                    : 'flex-start',
                flex: '1 1 0',
                minHeight: 0,
                overflow: 'hidden',
              }}
            >
              {}
              <Text
                component="div"
                size="md"
                style={{
                  whiteSpace: 'nowrap',
                  textOverflow: 'ellipsis',
                  overflow: 'hidden',
                }}
                fw={'bold'}
              >
                <Group gap="xs" wrap="nowrap">
                  {recording && (
                    <div
                      style={{
                        borderRadius: '50%',
                        width: '10px',
                        height: '10px',
                        display: 'flex',
                        flexShrink: 0,
                        backgroundColor: 'red',
                      }}
                    ></div>
                  )}
                  {program.title}
                </Group>
              </Text>

              {}
              {(seasonEpisodeLabel ||
                program.sub_title ||
                program.description) && (
                <Group
                  gap={4}
                  wrap="nowrap"
                  style={{ overflow: 'hidden', minWidth: 0 }}
                >
                  {seasonEpisodeLabel && (
                    <Badge
                      size="xs"
                      variant="light"
                      color="cyan"
                      styles={{
                        root: {
                          backgroundColor: 'rgba(20,90,110,0.55)',
                          flexShrink: 0,
                        },
                      }}
                    >
                      {seasonEpisodeLabel}
                    </Badge>
                  )}
                  {(program.sub_title || program.description) && (
                    <Text
                      size="xs"
                      fs={program.sub_title ? 'italic' : 'normal'}
                      style={{
                        whiteSpace: 'nowrap',
                        textOverflow: 'ellipsis',
                        overflow: 'hidden',
                        minWidth: 0,
                      }}
                      c={isPast ? '#718096' : '#e2e8f0'}
                    >
                      {program.sub_title || program.description}
                    </Text>
                  )}
                </Group>
              )}

              {}
              <Group gap={4} wrap="nowrap" style={{ overflow: 'hidden' }}>
                <Text
                  size="sm"
                  style={{
                    whiteSpace: 'nowrap',
                    flexShrink: 0,
                  }}
                >
                  {format(programStart, timeFormat)} -{' '}
                  {format(programEnd, timeFormat)}
                </Text>
                {program.is_live && (
                  <Badge
                    size="xs"
                    variant="light"
                    color="red"
                    styles={{
                      root: {
                        backgroundColor: 'rgba(120,20,20,0.55)',
                        flexShrink: 0,
                      },
                    }}
                  >
                    LIVE
                  </Badge>
                )}
                {program.is_new && (
                  <Badge
                    size="xs"
                    variant="light"
                    color="green"
                    styles={{
                      root: {
                        backgroundColor: 'rgba(20,100,20,0.55)',
                        flexShrink: 0,
                      },
                    }}
                  >
                    NEW
                  </Badge>
                )}
              </Group>
            </Box>

            {}
            {isLive &&
              (() => {
                const durationMs = programEndMs - programStartMs;
                if (durationMs <= 0) return null;
                const initialPct = calcProgressPct(
                  Date.now(),
                  programStartMs,
                  durationMs
                );
                return (
                  <Box
                    pos="absolute"
                    bottom={0}
                    left={0}
                    right={0}
                    h={4}
                    style={{
                      backgroundColor: 'rgba(255, 255, 255, 0.1)',
                      borderRadius: '0 0 8px 8px',
                      overflow: 'hidden',
                    }}
                  >
                    <Box
                      className="guide-progress-fill"
                      data-start-ms={programStartMs}
                      data-end-ms={programEndMs}
                      h="100%"
                      style={{
                        width: '100%',
                        backgroundColor: 'rgba(255, 255, 255, 0.5)',
                        borderRadius: '0 0 0 8px',
                        transformOrigin: 'left',
                        transform: `scaleX(${initialPct})`,
                      }}
                    />
                  </Box>
                );
              })()}
          </Paper>
        </Box>
      );
    },
    [handleProgramClick, recordingsByProgramId, start, timeFormat]
  );

  const contentWidth = useMemo(
    () => hourTimeline.length * HOUR_WIDTH + CHANNEL_WIDTH,
    [hourTimeline]
  );

  const virtualizedHeight = useMemo(() => guideHeight || 600, [guideHeight]);

  const virtualizedWidth = useMemo(() => {
    if (guideWidth) {
      return guideWidth;
    }
    if (typeof window !== 'undefined') {
      return Math.min(window.innerWidth, contentWidth);
    }
    return contentWidth;
  }, [guideWidth, contentWidth]);

  const itemKey = useCallback(
    (index) => filteredChannels[index]?.id ?? index,
    [filteredChannels]
  );

  const listData = useMemo(
    () => ({
      filteredChannels,
      programsByChannelId,
      rowHeights,
      renderProgram,
      handleLogoClick,
      contentWidth,
      guideScrollLeftRef,
      viewportWidth:
        guideWidth ||
        (typeof window !== 'undefined' ? window.innerWidth : 1200),
      timelineStartMs,
      settledScrollLeft,
      loadedProgramChannelIds,
    }),
    [
      filteredChannels,
      programsByChannelId,
      rowHeights,
      renderProgram,
      handleLogoClick,
      contentWidth,
      guideWidth,
      timelineStartMs,
      settledScrollLeft,
      loadedProgramChannelIds,
    ]
  );

  const onRowsRendered = useCallback((visible) => {
    setVisibleSpan((current) =>
      current.startIndex === visible.startIndex &&
      current.stopIndex === visible.stopIndex
        ? current
        : { startIndex: visible.startIndex, stopIndex: visible.stopIndex }
    );
  }, []);

  useEffect(() => {
    listRef.current?.scrollToRow({ index: 0, align: 'start' });
  }, [searchQuery, selectedGroupId, selectedProfileId]);

  const profileOptions = useMemo(() => getProfileOptions(profiles), [profiles]);

  const clearFilters = () => {
    setSearchQuery('');
    setSelectedGroupId('all');
    setSelectedProfileId('all');
  };

  const handleGroupChange = (value) => {
    setSelectedGroupId(value || 'all');
  };

  const handleProfileChange = (value) => {
    setSelectedProfileId(value || 'all');
  };

  const handleClearSearchQuery = () => {
    setSearchQuery('');
  };
  const handleChangeSearchQuery = (e) => {
    setSearchQuery(e.target.value);
  };

  return (
    <Box
      ref={tvGuideRef}
      className="tv-guide"
      style={{
        overflow: 'hidden',
      }}
      w={'100%'}
      h={'100%'}
      c="#ffffff"
      ff={'Roboto, sans-serif'}
    >
      {}
      <Flex
        direction="column"
        style={{
          zIndex: 1000,
          position: 'sticky',
        }}
        c="#ffffff"
        p={'12px 20px'}
        top={0}
      >
        {}
        <Flex justify="space-between" align="center" mb={12}>
          <Title order={3} fw={'bold'}>
            TV Guide
          </Title>
          <Flex align="center" gap="md">
            <Text>
              {format(now, `dddd, ${dateYearFormat} • ${timeFormat}`)}
            </Text>
            <Tooltip label="Jump to current time">
              <ActionIcon
                onClick={scrollToNow}
                variant="filled"
                size="md"
                radius="xl"
                color="teal"
              >
                <Clock size={16} />
              </ActionIcon>
            </Tooltip>
          </Flex>
        </Flex>

        {}
        <Flex gap="md" align="center">
          <TextInput
            placeholder="Search channels..."
            value={searchQuery}
            onChange={handleChangeSearchQuery}
            w={'250px'}
            leftSection={<Search size={16} />}
            rightSection={
              searchQuery ? (
                <ActionIcon
                  onClick={handleClearSearchQuery}
                  variant="subtle"
                  color="gray"
                  size="sm"
                >
                  <X size={14} />
                </ActionIcon>
              ) : null
            }
          />

          <Select
            placeholder="Filter by group"
            data={groupOptions}
            value={selectedGroupId}
            onChange={handleGroupChange}
            w={'220px'}
            clearable={allowAllGroups}
          />

          <Select
            placeholder="Filter by profile"
            data={profileOptions}
            value={selectedProfileId}
            onChange={handleProfileChange}
            w={'180px'}
            clearable={true}
          />

          {(searchQuery !== '' ||
            selectedGroupId !== 'all' ||
            selectedProfileId !== 'all') && (
            <Button variant="subtle" onClick={clearFilters} size="sm">
              Clear Filters
            </Button>
          )}

          {canManage && (
            <Button
              variant="filled"
              size="sm"
              onClick={openRules}
              style={{
                backgroundColor: '#245043',
              }}
              bd={'1px solid #3BA882'}
              color="#FFFFFF"
            >
              Series Rules
            </Button>
          )}

          <Text size="sm" c="dimmed">
            {filteredChannels.length}{' '}
            {filteredChannels.length === 1 ? 'channel' : 'channels'}
          </Text>
        </Flex>
      </Flex>

      {}
      <Box
        style={{
          flexDirection: 'column',
        }}
        display={'flex'}
        h={'calc(100vh - 120px)'}
      >
        {}
        <Box
          style={{
            zIndex: 100,
            position: 'sticky',
          }}
          display={'flex'}
          top={0}
        >
          {}
          <Box
            style={{
              flexShrink: 0,
              backgroundColor: '#18181B',
              borderBottom: '1px solid #27272A',
              borderRight: '1px solid #27272A',
              zIndex: 200,
            }}
            w={CHANNEL_WIDTH}
            miw={CHANNEL_WIDTH}
            h={'40px'}
            pos="sticky"
            left={0}
          />

          {}
          <Box
            style={{
              flex: 1,
              overflow: 'hidden',
            }}
            pos="relative"
          >
            <Box
              ref={timelineRef}
              style={{
                overflowX: 'auto',
                overflowY: 'hidden',
              }}
              pos="relative"
              onScroll={handleTimelineScroll}
              onWheel={handleTimelineWheel}
            >
              <Box
                style={{
                  backgroundColor: '#1E2A27',
                  borderBottom: '1px solid #27272A',
                }}
                display={'flex'}
                w={hourTimeline.length * HOUR_WIDTH}
                pos="relative"
              >
                <HourTimeline
                  hourTimeline={hourTimeline}
                  timeFormat={timeFormat}
                  formatDayLabel={formatDayLabel}
                  handleTimeClick={handleTimeClick}
                />
              </Box>
            </Box>
          </Box>
        </Box>

        {}
        <Box
          ref={guideContainerRef}
          style={{
            flex: 1,
            overflow: 'hidden',
          }}
          pos="relative"
        >
          <LoadingOverlay visible={isChannelsLoading} />
          {nowPosition >= 0 && (
            <Box
              ref={nowLineRef}
              style={{
                backgroundColor: '#38b2ac',
                zIndex: 15,
                pointerEvents: 'none',
                left: `${((Date.now() - timelineStartMs) / 60000 / MINUTE_INCREMENT) * MINUTE_BLOCK_WIDTH + CHANNEL_WIDTH - guideScrollLeftRef.current}px`,
              }}
              pos="absolute"
              top={0}
              bottom={0}
              w={'2px'}
            >
              {}
              <Box
                pos="absolute"
                top={-1}
                style={{
                  transform: 'translateX(-6px)',
                  width: 0,
                  height: 0,
                  borderLeft: '7px solid transparent',
                  borderRight: '7px solid transparent',
                  borderTop: '9px solid #38b2ac',
                  filter: 'drop-shadow(0 1px 3px rgba(56, 178, 172, 0.5))',
                }}
              />
            </Box>
          )}

          {filteredChannels.length > 0 ? (
            <List
              className="guide-list-outer"
              style={{ height: virtualizedHeight, width: virtualizedWidth }}
              rowCount={filteredChannels.length}
              rowHeight={getItemSize}
              rowKey={itemKey}
              rowProps={listData}
              listRef={listRef}
              overscanCount={8}
              onRowsRendered={onRowsRendered}
              rowComponent={GuideRow}
            />
          ) : (
            <Box p={'30px'} ta="center" color="#a0aec0">
              <Text size="lg">No channels match your filters</Text>
              <Button variant="subtle" onClick={clearFilters} mt={10}>
                Clear Filters
              </Button>
            </Box>
          )}
        </Box>
      </Box>

      {}
      {recordChoiceOpen && recordChoiceProgram && (
        <ErrorBoundary inline>
          <Suspense fallback={<LoadingOverlay />}>
            <ProgramRecordingModal
              opened={recordChoiceOpen}
              onClose={() => setRecordChoiceOpen(false)}
              program={recordChoiceProgram}
              recording={recordingForProgram}
              existingRuleMode={existingRuleMode}
              existingRule={existingRule}
              epgSourceId={
                recordChoiceChannel?.epg_data_id
                  ? tvgsById[recordChoiceChannel.epg_data_id]?.epg_source
                  : null
              }
              onRecordOne={() =>
                recordOne(recordChoiceProgram, recordChoiceChannel)
              }
              onRecordSeriesAll={() =>
                saveSeriesRule(recordChoiceProgram, 'all')
              }
              onRecordSeriesNew={() =>
                saveSeriesRule(recordChoiceProgram, 'new')
              }
              onExistingRuleModeChange={setExistingRuleMode}
            />
          </Suspense>
        </ErrorBoundary>
      )}

      {}
      {rulesOpen && (
        <ErrorBoundary inline>
          <Suspense fallback={<LoadingOverlay />}>
            <SeriesRecordingModal
              opened={rulesOpen}
              onClose={() => setRulesOpen(false)}
              rules={rules}
              onRulesUpdate={setRules}
            />
          </Suspense>
        </ErrorBoundary>
      )}

      {}
      {selectedProgram && (
        <ErrorBoundary inline>
          <Suspense fallback={<LoadingOverlay />}>
            <ProgramDetailModal
              program={selectedProgram}
              channel={selectedChannel}
              recording={recordingForProgram}
              opened={!!selectedProgram}
              onClose={handleCloseModal}
              onRecord={
                canManage
                  ? (program) => openRecordChoice(program, selectedChannel)
                  : undefined
              }
            />
          </Suspense>
        </ErrorBoundary>
      )}
    </Box>
  );
}
