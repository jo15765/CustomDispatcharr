import { USER_LEVELS } from '../constants';

export const DVR_ACCESS = {
  NONE: 'none',
  VIEW: 'view',
  MANAGE: 'manage',
};

export const getDvrAccess = (user) => {
  if (!user) return DVR_ACCESS.NONE;
  if (user.user_level >= USER_LEVELS.ADMIN) return DVR_ACCESS.MANAGE;
  if (user.user_level < USER_LEVELS.STANDARD) return DVR_ACCESS.NONE;
  const raw = (user.custom_properties || {}).dvr_access;
  if (
    raw === DVR_ACCESS.NONE ||
    raw === DVR_ACCESS.VIEW ||
    raw === DVR_ACCESS.MANAGE
  ) {
    return raw;
  }
  return DVR_ACCESS.VIEW;
};

export const canManageDvr = (user) => getDvrAccess(user) === DVR_ACCESS.MANAGE;

export const canViewDvr = (user) => getDvrAccess(user) !== DVR_ACCESS.NONE;
