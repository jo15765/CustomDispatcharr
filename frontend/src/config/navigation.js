import {
  ListOrdered,
  Play,
  Database,
  LayoutGrid,
  PanelsTopLeft,
  Settings as LucideSettings,
  ChartLine,
  Video,
  PlugZap,
  User,
  FileImage,
  Webhook,
  MonitorCog,
  ScrollText,
} from 'lucide-react';

const SETTINGS_NAV_BASE = { label: 'Settings', icon: LucideSettings, path: '/settings', panel: 'settings' };

export const NAV_ITEMS = {
  channels: {
    id: 'channels',
    label: 'Channels',
    icon: ListOrdered,
    path: '/channels',
    adminOnly: false,
    hasBadge: true,
  },
  vods: {
    id: 'vods',
    label: 'VODs',
    icon: Video,
    path: '/vods',
    adminOnly: true,
  },
  sources: {
    id: 'sources',
    label: 'M3U & EPG Manager',
    icon: Play,
    path: '/sources',
    adminOnly: true,
  },
  guide: {
    id: 'guide',
    label: 'TV Guide',
    icon: LayoutGrid,
    path: '/guide',
    adminOnly: false,
  },
  dvr: {
    id: 'dvr',
    label: 'DVR',
    icon: Database,
    path: '/dvr',
    adminOnly: true,
  },
  stats: {
    id: 'stats',
    label: 'Stats',
    icon: ChartLine,
    path: '/stats',
    adminOnly: true,
  },
  plugins: {
    id: 'plugins',
    label: 'Plugins',
    icon: PlugZap,
    path: '/plugins',
    panel: 'plugins',
    adminOnly: true,

    dynamicPinned: true,
  },
  pluginPages: {
    id: 'pluginPages',
    label: 'Plugin Pages',
    icon: PanelsTopLeft,
    adminOnly: true,

    dynamicPluginPages: true,
  },
  system: {
    id: 'system',
    label: 'System',
    icon: MonitorCog,
    adminOnly: true,
    canHide: false,
    paths: [
      { label: 'Users', icon: User, path: '/users' },
      { label: 'Logo Manager', icon: FileImage, path: '/logos' },
      { label: 'Connect', icon: Webhook, path: '/connect' },
      { label: 'Logs', icon: ScrollText, path: '/logs', requires: 'logPersist' },
      { ...SETTINGS_NAV_BASE },
    ],
  },
  settings: {
    id: 'settings',
    ...SETTINGS_NAV_BASE,
    adminOnly: false,
    canHide: false,
  },
};

export const DEFAULT_ADMIN_ORDER = [
  'channels',
  'vods',
  'sources',
  'guide',
  'dvr',
  'stats',
  'plugins',
  'pluginPages',
  'system',
];

export const DEFAULT_USER_ORDER = [
  'channels',
  'guide',
  'settings',
];

const isGroupedItem = (item) =>
  Boolean(item.paths || item.dynamicPinned || item.dynamicPluginPages);

export const isGroupBoundary = (navItems, idx) =>
  idx > 0 && (isGroupedItem(navItems[idx]) || isGroupedItem(navItems[idx - 1]));

export const getDefaultOrder = (
  isAdmin,
  { canViewDvr = false, canViewVod = false } = {}
) => {
  let order = isAdmin ? [...DEFAULT_ADMIN_ORDER] : [...DEFAULT_USER_ORDER];

  if (!isAdmin && canViewVod && !order.includes('vods')) {
    const channelsIdx = order.indexOf('channels');
    const insertAt = channelsIdx >= 0 ? channelsIdx + 1 : 0;
    order = [...order.slice(0, insertAt), 'vods', ...order.slice(insertAt)];
  }

  if (!isAdmin && canViewDvr && !order.includes('dvr')) {
    const guideIdx = order.indexOf('guide');
    const insertAt = guideIdx >= 0 ? guideIdx + 1 : order.length - 1;
    order = [...order.slice(0, insertAt), 'dvr', ...order.slice(insertAt)];
  }

  return order;
};

export const getOrderedNavItems = (
  userOrder,
  isAdmin,
  channelIds = [],
  access = {}
) => {
  const defaultOrder = getDefaultOrder(isAdmin, access);

  let order;
  if (userOrder && Array.isArray(userOrder) && userOrder.length > 0) {

    const filteredOrder = userOrder.filter((id) => defaultOrder.includes(id));

    const missingItems = defaultOrder.filter(
      (id) => !filteredOrder.includes(id)
    );

    order = [...filteredOrder, ...missingItems];
  } else {
    order = defaultOrder;
  }

  return order.map((id) => {
    const item = NAV_ITEMS[id];
    if (!item) return null;

    if (item.paths) {
      return {
        id: item.id,
        label: item.label,
        icon: item.icon,

        paths: item.paths.filter(
          (entry) => !entry.requires || access[entry.requires] !== false
        ),
        canHide: item.canHide,
      };
    }

    const navItem = {
      id: item.id,
      label: item.label,
      icon: item.icon,
      path: item.path,
      canHide: item.canHide,
      panel: item.panel,
      dynamicPinned: item.dynamicPinned,
      dynamicPluginPages: item.dynamicPluginPages,
    };

    if (id === 'channels') {
      navItem.badge = `(${Array.isArray(channelIds) ? channelIds.length : 0})`;
    }

    return navItem;
  }).filter(Boolean);
};
