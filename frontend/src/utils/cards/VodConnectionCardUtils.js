import { format, getNowMs, toFriendlyDuration } from '../dateTimeUtils.js';

export const getMovieDisplayTitle = (vodContent) => {
  return vodContent.content_name;
};

export const getEpisodeDisplayTitle = (metadata) => {
  const season = metadata.season_number
    ? `S${metadata.season_number.toString().padStart(2, '0')}`
    : 'S??';
  const episode = metadata.episode_number
    ? `E${metadata.episode_number.toString().padStart(2, '0')}`
    : 'E??';
  return `${metadata.series_name} - ${season}${episode}`;
};

export const getMovieSubtitle = (metadata) => {
  const parts = [];
  if (metadata.genre) parts.push(metadata.genre);

  return parts;
};

export const getEpisodeSubtitle = (metadata) => {
  return [metadata.episode_name || 'Episode'];
};

export const calculateProgress = (connection, duration_secs) => {
  if (!connection || !duration_secs) {
    return {
      percentage: 0,
      currentTime: 0,
      totalTime: duration_secs || 0,
    };
  }

  const totalSeconds = duration_secs;
  let percentage = 0;
  let currentTime = 0;
  const now = getNowMs() / 1000;

  if (
    connection.last_seek_percentage &&
    connection.last_seek_percentage > 0 &&
    connection.last_seek_timestamp
  ) {

    const seekPosition = Math.round(
      (connection.last_seek_percentage / 100) * totalSeconds
    );

    const elapsedSinceSeek = now - connection.last_seek_timestamp;
    currentTime = seekPosition + Math.floor(elapsedSinceSeek);

    currentTime = Math.min(currentTime, totalSeconds);

    percentage = (currentTime / totalSeconds) * 100;
  }

  else if (connection.position_seconds && connection.position_seconds > 0) {
    currentTime = connection.position_seconds;
    percentage = (currentTime / totalSeconds) * 100;
  }

  return {
    percentage: Math.min(percentage, 100),
    currentTime: Math.max(0, currentTime),
    totalTime: totalSeconds,
  };
};

export const calculateConnectionDuration = (connection) => {

  if (connection.duration && connection.duration > 0) {
    return toFriendlyDuration(connection.duration, 'seconds');
  }

  if (connection.client_id && connection.client_id.startsWith('vod_')) {
    try {
      const parts = connection.client_id.split('_');
      if (parts.length >= 2) {
        const clientStartTime = parseInt(parts[1]) / 1000;
        const currentTime = getNowMs() / 1000;
        return toFriendlyDuration(currentTime - clientStartTime, 'seconds');
      }
    } catch {

    }
  }

  return 'Unknown duration';
};

export const calculateConnectionStartTime = (
  connection,
  fullDateTimeFormat
) => {
  if (connection.connected_at) {
    return format(connection.connected_at * 1000, fullDateTimeFormat);
  }

  if (connection.client_id && connection.client_id.startsWith('vod_')) {
    try {
      const parts = connection.client_id.split('_');
      if (parts.length >= 2) {
        const clientStartTime = parseInt(parts[1]);
        return format(clientStartTime, fullDateTimeFormat);
      }
    } catch {

    }
  }

  return 'Unknown';
};
