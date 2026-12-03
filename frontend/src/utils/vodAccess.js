import { USER_LEVELS } from '../constants';

const isVodFlagEnabled = (user, flag) => {
  if (!user) return false;
  if (user.user_level >= USER_LEVELS.ADMIN) return true;
  if (user.user_level < USER_LEVELS.STANDARD) return false;
  return (user.custom_properties || {})[flag] !== false;
};

export const isVodMoviesEnabled = (user) =>
  isVodFlagEnabled(user, 'vod_movies_enabled');

export const isVodSeriesEnabled = (user) =>
  isVodFlagEnabled(user, 'vod_series_enabled');

export const canViewVod = (user) =>
  isVodMoviesEnabled(user) || isVodSeriesEnabled(user);
