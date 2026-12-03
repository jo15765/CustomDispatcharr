import {
  convertToMs,
  initializeTime,
  startOfDay,
  isBefore,
  isAfter,
  isSame,
  add,
  diff,
  format,
  getNow,
  getNowMs,
  roundToNearest,
} from './dateTimeUtils.js';
import API from '../api.js';

export const PROGRAM_HEIGHT = 90;

export const CHANNEL_WIDTH = 120;
export const HOUR_WIDTH = 450;
export const MINUTE_INCREMENT = 15;
export const MINUTE_BLOCK_WIDTH = HOUR_WIDTH / (60 / MINUTE_INCREMENT);

export const PX_PER_MS = MINUTE_BLOCK_WIDTH / (MINUTE_INCREMENT * 60000);

export const PROGRAM_GAP_PX = 2;

export function buildChannelIdMap(channels, tvgsById, epgs = {}) {
  const map = new Map();
  channels.forEach((channel) => {
    const tvgRecord = channel.epg_data_id
      ? tvgsById[channel.epg_data_id]
      : null;

    let tvgId;
    if (tvgRecord?.epg_source) {
      const epgSource = epgs[tvgRecord.epg_source];
      if (epgSource?.source_type === 'dummy') {

        tvgId = channel.uuid;
      } else {

        tvgId = tvgRecord.tvg_id ?? channel.uuid;
      }
    } else {

      tvgId = channel.uuid;
    }

    if (tvgId) {
      const tvgKey = String(tvgId);
      if (!map.has(tvgKey)) {
        map.set(tvgKey, []);
      }
      map.get(tvgKey).push(channel.id);
    }
  });
  return map;
}

export const mapProgramsByChannel = (programs, channelIdByTvgId) => {
  if (!programs?.length || !channelIdByTvgId?.size) {
    return new Map();
  }

  const map = new Map();
  const nowMs = getNowMs();

  programs.forEach((program) => {
    const channelIds = channelIdByTvgId.get(String(program.tvg_id));
    if (!channelIds || channelIds.length === 0) {
      return;
    }

    const startMs = program.startMs ?? convertToMs(program.start_time);
    const endMs = program.endMs ?? convertToMs(program.end_time);

    const programData = {
      ...program,
      startMs,
      endMs,
      programStart: initializeTime(startMs),
      programEnd: initializeTime(endMs),

      isLive: nowMs >= startMs && nowMs < endMs,
      isPast: nowMs >= endMs,
    };

    channelIds.forEach((channelId) => {
      if (!map.has(channelId)) {
        map.set(channelId, []);
      }
      map.get(channelId).push(programData);
    });
  });

  map.forEach((list) => {
    list.sort((a, b) => a.startMs - b.startMs);
  });

  return map;
};

export function computeRowHeights(
  filteredChannels,
  defaultHeight = PROGRAM_HEIGHT
) {
  if (!filteredChannels?.length) {
    return [];
  }

  return filteredChannels.map(() => defaultHeight);
}

export const fetchPrograms = async (params = new URLSearchParams()) => {
  console.log('Fetching program grid...');
  const fetched = await API.getGrid(params);
  console.log(`Received ${fetched.length} programs`);

  return fetched.map((program) => {
    return {
      ...program,
      startMs: convertToMs(program.start_time),
      endMs: convertToMs(program.end_time),
    };
  });
};

export const sortChannels = (channels) => {

  const sortedChannels = Object.values(channels).sort(
    (a, b) => (a.channel_number || Infinity) - (b.channel_number || Infinity)
  );

  console.log(`Using all ${sortedChannels.length} available channels`);
  return sortedChannels;
};

export const filterGuideChannels = (
  guideChannels,
  searchQuery,
  selectedGroupId,
  selectedProfileId,
  profiles
) => {
  let enabledIds = null;
  if (selectedProfileId !== 'all') {
    const profileChannels = profiles[selectedProfileId]?.channels || [];
    if (profileChannels instanceof Set) {
      enabledIds = profileChannels;
    } else if (Array.isArray(profileChannels)) {
      enabledIds = new Set(
        profileChannels.filter((pc) => pc.enabled).map((pc) => pc.id)
      );
    } else {
      enabledIds = new Set();
    }
  }
  const query = searchQuery ? searchQuery.toLowerCase() : '';
  const groupId =
    selectedGroupId !== 'all' ? parseInt(selectedGroupId, 10) : null;

  return guideChannels.filter((channel) => {
    if (query && !String(channel.name || '').toLowerCase().includes(query)) {
      return false;
    }
    if (groupId !== null && channel.channel_group_id !== groupId) return false;
    if (enabledIds && !enabledIds.has(channel.id)) return false;
    return true;
  });
};

export const calculateEarliestProgramStart = (programs, defaultStart) => {
  if (!programs.length) return defaultStart;
  return programs.reduce((acc, p) => {
    const s = initializeTime(p.start_time);
    return isBefore(s, acc) ? s : acc;
  }, defaultStart);
};

export const calculateLatestProgramEnd = (programs, defaultEnd) => {
  if (!programs.length) return defaultEnd;
  return programs.reduce((acc, p) => {
    const e = initializeTime(p.end_time);
    return isAfter(e, acc) ? e : acc;
  }, defaultEnd);
};

export const calculateStart = (earliestProgramStart, defaultStart) => {
  return isBefore(earliestProgramStart, defaultStart)
    ? earliestProgramStart
    : defaultStart;
};

export const calculateEnd = (latestProgramEnd, defaultEnd) => {
  return isAfter(latestProgramEnd, defaultEnd) ? latestProgramEnd : defaultEnd;
};

export const mapChannelsById = (guideChannels) => {
  const map = new Map();
  guideChannels.forEach((channel) => {
    map.set(channel.id, channel);
  });
  return map;
};

const _terminalStatuses = new Set([
  'stopped',
  'completed',
  'interrupted',
  'failed',
]);

export const mapRecordingsByProgramId = (recordings) => {
  const map = new Map();
  (recordings || []).forEach((recording) => {
    const programId = recording?.custom_properties?.program?.id;
    const status = recording?.custom_properties?.status;

    if (programId != null && !_terminalStatuses.has(status)) {
      map.set(programId, recording);
    }
  });
  return map;
};

export const formatTime = (time, dateFormat) => {
  const today = startOfDay(getNow());
  const tomorrow = add(today, 1, 'day');
  const weekLater = add(today, 7, 'day');
  const day = startOfDay(time);

  if (isSame(day, today, 'day')) {
    return 'Today';
  } else if (isSame(day, tomorrow, 'day')) {
    return 'Tomorrow';
  } else if (isBefore(day, weekLater)) {

    return format(time, 'dddd');
  } else {

    return format(time, dateFormat);
  }
};

export const calculateHourTimeline = (start, end, formatDayLabel) => {
  const hours = [];
  let current = start;
  let currentDay = null;

  while (isBefore(current, end)) {

    const day = startOfDay(current);
    const isNewDay = !currentDay || !isSame(day, currentDay, 'day');

    if (isNewDay) {
      currentDay = day;
    }

    hours.push({
      time: current,
      isNewDay,
      dayLabel: formatDayLabel(current),
    });

    current = add(current, 1, 'hour');
  }
  return hours;
};

export const calculateNowPosition = (now, start, end) => {
  if (isBefore(now, start) || isAfter(now, end)) return -1;
  const minutesSinceStart = diff(now, start, 'minute');
  return (minutesSinceStart / MINUTE_INCREMENT) * MINUTE_BLOCK_WIDTH;
};

export const calculateScrollPosition = (now, start) => {
  const roundedNow = roundToNearest(now, 30);
  const nowOffset = diff(roundedNow, start, 'minute');
  const scrollPosition =
    (nowOffset / MINUTE_INCREMENT) * MINUTE_BLOCK_WIDTH - MINUTE_BLOCK_WIDTH;

  return Math.max(scrollPosition, 0);
};

export const matchChannelByTvgId = (channelIdByTvgId, channelById, tvgId) => {
  const channelIds = channelIdByTvgId.get(String(tvgId));
  if (!channelIds || channelIds.length === 0) {
    return null;
  }

  return channelById.get(channelIds[0]) || null;
};

export const fetchRules = async () => {
  return await API.listSeriesRules();
};

export const getRuleByProgram = (rules, program, epgSourceId = null) => {
  const matches = (rules || []).filter(
    (r) =>
      String(r.tvg_id) === String(program.tvg_id) &&
      (!r.title || r.title === program.title)
  );
  if (matches.length === 0) return undefined;
  if (epgSourceId != null && epgSourceId !== '') {
    const sourced = matches.find(
      (r) => String(r.epg_source_id) === String(epgSourceId)
    );
    if (sourced) return sourced;
    const unsourced = matches.find(
      (r) => r.epg_source_id == null || r.epg_source_id === ''
    );
    if (unsourced) return unsourced;
  }
  return matches[0];
};

export const createRecording = async (values) => {
  await API.createRecording(values);
};

export const createSeriesRule = async (values) => {
  await API.createSeriesRule(values);
};

export const calculateLeftScrollPosition = (program, start) => {
  const programStartMs = program.startMs ?? convertToMs(program.start_time);
  const startOffsetMinutes = (programStartMs - convertToMs(start)) / 60000;

  return (startOffsetMinutes / MINUTE_INCREMENT) * MINUTE_BLOCK_WIDTH;
};

export const calculateDesiredScrollPosition = (leftPx) => {
  return Math.max(0, leftPx - 20);
};

export const calculateScrollPositionByTimeClick = (
  event,
  clickedTime,
  start
) => {
  const rect = event.currentTarget.getBoundingClientRect();
  const clickPositionX = event.clientX - rect.left;
  const percentageAcross = clickPositionX / rect.width;
  const minuteWithinHour = percentageAcross * 60;

  const snappedMinute = Math.round(minuteWithinHour / 15) * 15;

  const adjustedTime =
    snappedMinute === 60
      ? add(clickedTime, 1, 'hour').minute(0)
      : clickedTime.minute(snappedMinute);

  const snappedOffset = diff(adjustedTime, start, 'minute');
  return (snappedOffset / MINUTE_INCREMENT) * MINUTE_BLOCK_WIDTH;
};

export const getGroupOptions = (channelGroups, guideChannels) => {
  const options = [{ value: 'all', label: 'All Channel Groups' }];

  if (channelGroups && guideChannels.length > 0) {

    const usedGroupIds = new Set();
    guideChannels.forEach((channel) => {
      if (channel.channel_group_id) {
        usedGroupIds.add(channel.channel_group_id);
      }
    });

    Object.values(channelGroups)
      .filter((group) => usedGroupIds.has(group.id))
      .sort((a, b) => a.name.localeCompare(b.name))
      .forEach((group) => {
        options.push({
          value: group.id.toString(),
          label: group.name,
        });
      });
  }
  return options;
};

export const getProfileOptions = (profiles) => {
  const options = [{ value: 'all', label: 'All Profiles' }];

  if (profiles) {
    Object.values(profiles).forEach((profile) => {
      if (profile.id !== '0') {

        options.push({
          value: profile.id.toString(),
          label: profile.name,
        });
      }
    });
  }

  return options;
};

export const calcProgressPct = (nowMs, startMs, durationMs) => {
  const elapsedPx = (nowMs - startMs) * PX_PER_MS;
  const durationPx = durationMs * PX_PER_MS;
  const cardWidth = durationPx - PROGRAM_GAP_PX * 2;
  return Math.min(1, Math.max(0, (elapsedPx - PROGRAM_GAP_PX) / cardWidth));
};

export const formatSeasonEpisode = (season, episode) => {
  if (season != null && episode != null)
    return `S${String(season).padStart(2, '0')}E${String(episode).padStart(2, '0')}`;
  if (season != null) return `S${String(season).padStart(2, '0')}`;
  if (episode != null) return `E${String(episode).padStart(2, '0')}`;
  return null;
};

export const deleteSeriesRuleByTvgId = async (tvg_id, title, epg_source_id) => {
  await API.deleteSeriesRule(tvg_id, title, epg_source_id);
};

export const evaluateSeriesRulesByTvgId = async (tvg_id) => {
  await API.evaluateSeriesRules(tvg_id);
};
