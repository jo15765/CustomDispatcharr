import { create } from 'zustand';
import useSettingsStore from './settings';
import useChannelsStore from './channels';
import usePlaylistsStore from './playlists';
import useEPGsStore from './epgs';
import useStreamProfilesStore from './streamProfiles';
import useOutputProfilesStore from './outputProfiles';
import useUserAgentsStore from './userAgents';
import useServerGroupsStore from './serverGroups';
import useUsersStore from './users';
import { usePluginStore } from './plugins';
import API from '../api';
import { USER_LEVELS } from '../constants';
import { DEFAULT_ADMIN_ORDER, DEFAULT_USER_ORDER } from '../config/navigation';

const decodeToken = (token) => {
  if (!token) return null;
  const payload = token.split('.')[1];
  const decodedPayload = JSON.parse(atob(payload));
  return decodedPayload.exp;
};

const isTokenExpired = (expirationTime) => {
  const now = Math.floor(Date.now() / 1000);
  return now >= expirationTime;
};

const storeTokens = (set, response) => {
  const expiration = decodeToken(response.access);
  set({
    accessToken: response.access,
    refreshToken: response.refresh,
    tokenExpiration: expiration,
  });
  localStorage.setItem('accessToken', response.access);
  localStorage.setItem('refreshToken', response.refresh);
  localStorage.setItem('tokenExpiration', expiration);
};

const useAuthStore = create((set, get) => ({
  isAuthenticated: false,
  isInitialized: false,
  isInitializing: false,
  isCheckingAuth: true,
  proxyAuthOptOut: false,
  user: {
    username: '',
    email: '',
    user_level: '',
    custom_properties: {},
  },
  isLoading: false,
  error: null,

  setUser: (user) => set({ user }),

  updateUserPreferences: async (preferences) => {
    const currentUser = get().user;

    set({
      user: {
        ...currentUser,
        custom_properties: {
          ...currentUser.custom_properties,
          ...preferences,
        },
      },
    });

    try {

      const response = await API.updateMe({
        custom_properties: preferences,
      });
      set({ user: response });
      return response;
    } catch (error) {

      set({ user: currentUser });
      throw error;
    }
  },

  getNavOrder: () => {
    const user = get().user;
    return user?.custom_properties?.navOrder || null;
  },

  setNavOrder: async (navOrder) => {
    return await get().updateUserPreferences({ navOrder });
  },

  getHiddenNav: () => {
    const user = get().user;
    const hiddenNav = user?.custom_properties?.hiddenNav || [];

    const isAdmin = user?.user_level >= USER_LEVELS.ADMIN;
    const validIds = new Set(
      isAdmin ? DEFAULT_ADMIN_ORDER : DEFAULT_USER_ORDER
    );
    return hiddenNav.filter((id) => validIds.has(id));
  },

  toggleNavVisibility: async (itemId) => {
    const hiddenNav = get().getHiddenNav();
    const newHiddenNav = hiddenNav.includes(itemId)
      ? hiddenNav.filter((id) => id !== itemId)
      : [...hiddenNav, itemId];
    return await get().updateUserPreferences({ hiddenNav: newHiddenNav });
  },

  getPinnedPlugins: () => {
    const user = get().user;
    return user?.custom_properties?.pinnedPlugins || [];
  },

  togglePinnedPlugin: async (pluginKey) => {
    const pinnedPlugins = get().getPinnedPlugins();
    const newPinnedPlugins = pinnedPlugins.includes(pluginKey)
      ? pinnedPlugins.filter((key) => key !== pluginKey)
      : [...pinnedPlugins, pluginKey];
    return await get().updateUserPreferences({ pinnedPlugins: newPinnedPlugins });
  },

  initData: async () => {

    if (get().isInitializing || get().isInitialized) {
      return;
    }

    set({ isInitializing: true });

    try {
      const user = await API.me();
      if (user.user_level <= USER_LEVELS.STREAMER) {
        throw new Error('Unauthorized');
      }

      set({ user });

      await useSettingsStore.getState().fetchSettings();

      const loadGuideNames = useEPGsStore.getState().fetchEPGData?.();
      await Promise.all([
        useChannelsStore.getState().fetchChannelGroups(),
        useChannelsStore.getState().fetchChannelProfiles(),
        usePlaylistsStore.getState().fetchPlaylists(),
        useEPGsStore.getState().fetchEPGs(),
        useStreamProfilesStore.getState().fetchProfiles(),
        useOutputProfilesStore.getState().fetchProfiles(),
        useUserAgentsStore.getState().fetchUserAgents(),
        useServerGroupsStore.getState().fetchServerGroups(),
        useChannelsStore.getState().fetchChannelIds(),
      ]);
      void loadGuideNames;

      if (user.user_level >= USER_LEVELS.ADMIN) {
        await Promise.all([
          useUsersStore.getState().fetchUsers(),
          usePluginStore.getState().fetchPlugins(),
        ]);
      }

      set({
        isAuthenticated: true,
        isInitialized: true,
        isInitializing: false,
        isCheckingAuth: false,
      });

    } catch (error) {
      console.error('Error initializing data:', error);
      set({ isInitializing: false });
      throw error;
    }
  },

  accessToken: localStorage.getItem('accessToken') || null,
  refreshToken: localStorage.getItem('refreshToken') || null,
  tokenExpiration: localStorage.getItem('tokenExpiration') || null,
  superuserExists: null,
  setupAllowed: null,
  setupClientIp: '',

  setIsAuthenticated: (isAuthenticated) => set({ isAuthenticated }),

  setSuperuserStatus: (status) =>
    set({
      superuserExists: status?.superuser_exists ?? true,
      setupAllowed: status?.setup_allowed ?? null,
      setupClientIp: status?.client_ip ?? '',
    }),

  getToken: async () => {
    const tokenExpiration = localStorage.getItem('tokenExpiration');

    return isTokenExpired(tokenExpiration)
      ? await get().getRefreshToken()
      : localStorage.getItem('accessToken');
  },

  login: async ({ username, password }) => {
    try {
      const response = await API.login(username, password);
      if (response.access) {
        set({ proxyAuthOptOut: false });
        storeTokens(set, response);

      }
    } catch (error) {
      console.error('Login failed:', error);
    }
  },

  proxyLogin: async () => {
    if (get().proxyAuthOptOut) {
      return false;
    }

    const response = await API.proxyLogin();
    if (!response) {
      return false;
    }

    storeTokens(set, response);
    return true;
  },

  getRefreshToken: async () => {
    const refreshToken = localStorage.getItem('refreshToken');
    if (!refreshToken) return false;

    try {
      const data = await API.refreshToken(refreshToken);
      if (data?.access) {
        set({
          accessToken: data.access,
          tokenExpiration: decodeToken(data.access),
        });
        localStorage.setItem('accessToken', data.access);
        localStorage.setItem('tokenExpiration', decodeToken(data.access));

        return data.access;
      }
      return false;
    } catch (error) {
      console.error('Token refresh failed:', error);
      await get().logout();
      return false;
    }
  },

  logout: async ({ explicit = false } = {}) => {
    if (explicit) {
      set({ proxyAuthOptOut: true });
    }

    try {
      await API.logout();
    } catch (error) {

      console.error('Logout API call failed:', error);
    }

    set({
      accessToken: null,
      refreshToken: null,
      tokenExpiration: null,
      isAuthenticated: false,
      isInitialized: false,
      isInitializing: false,
      isCheckingAuth: false,
      user: null,
    });
    localStorage.removeItem('accessToken');
    localStorage.removeItem('refreshToken');
    localStorage.removeItem('tokenExpiration');
  },

  initializeAuth: async () => {
    const refreshToken = localStorage.getItem('refreshToken') || null;

    if (refreshToken) {
      const loggedIn = await get().getRefreshToken();
      if (loggedIn) {
        return true;
      }
    }

    set({ isCheckingAuth: true });
    return await get().proxyLogin();
  },
}));

export default useAuthStore;
