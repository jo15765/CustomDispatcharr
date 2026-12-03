import { USER_LEVEL_LABELS } from '../../constants';
import { getPublicBaseUrl } from '../networkUtils';

export const getUserFullName = (user) =>
  `${user.first_name || ''} ${user.last_name || ''}`.trim();

const getSortValue = (user, column) => {
  switch (column) {
    case 'name':
      return getUserFullName(user);
    default:

      return user[column];
  }
};

export const getSortedUsers = (users, compareColumn, compareDesc) => {

  return [...users].sort((a, b) => {
    const aVal = getSortValue(a, compareColumn);
    const bVal = getSortValue(b, compareColumn);

    const aEmpty = aVal == null || aVal === '';
    const bEmpty = bVal == null || bVal === '';
    if (aEmpty && bEmpty) return 0;
    if (aEmpty) return 1;
    if (bEmpty) return -1;

    const comparison =
      typeof aVal === 'string'
        ? aVal.localeCompare(bVal, undefined, { sensitivity: 'base' })
        : aVal < bVal
          ? -1
          : aVal > bVal
            ? 1
            : 0;

    return compareDesc ? -comparison : comparison;
  });
};

const getSearchableText = (user) =>
  [
    user.username,
    getUserFullName(user),
    user.email,
    USER_LEVEL_LABELS[user.user_level],
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();

export const getFilteredUsers = (users, search) => {
  const query = (search || '').trim().toLowerCase();
  if (!query) return users;

  return users.filter((user) => getSearchableText(user).includes(query));
};

export const buildUserXcUrls = (user, envMode) => {
  const xcPassword = user.custom_properties?.xc_password;
  if (!xcPassword) return null;

  const server = getPublicBaseUrl(envMode);
  const credentials = new URLSearchParams({
    username: user.username,
    password: xcPassword,
  }).toString();

  return {
    server,
    m3u: `${server}/get.php?${credentials}`,
    epg: `${server}/xmltv.php?${credentials}`,

    details: [
      `Server: ${server}`,
      `Username: ${user.username}`,
      `Password: ${xcPassword}`,
    ].join('\n'),
  };
};
