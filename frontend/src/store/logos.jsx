import { create } from 'zustand';
import api from '../api';

const getLogosArray = (response) => {
  return Array.isArray(response) ? response : response.results || [];
};

const useLogosStore = create((set, get) => ({
  logos: {},
  channelLogos: {},
  isLoading: false,
  backgroundLoading: false,
  hasLoadedAll: false,
  hasLoadedChannelLogos: false,
  error: null,
  allowLogoRendering: false,

  enableLogoRendering: () => set({ allowLogoRendering: true }),

  addLogo: (newLogo) =>
    set((state) => {

      const newLogos = {
        ...state.logos,
        [newLogo.id]: { ...newLogo },
      };

      const newChannelLogos = state.hasLoadedChannelLogos
        ? {
            ...state.channelLogos,
            [newLogo.id]: { ...newLogo },
          }
        : state.channelLogos;

      return {
        logos: newLogos,
        channelLogos: newChannelLogos,
      };
    }),

  updateLogo: (logo) =>
    set((state) => ({
      logos: {
        ...state.logos,
        [logo.id]: { ...logo },
      },

      channelLogos: state.channelLogos[logo.id]
        ? {
            ...state.channelLogos,
            [logo.id]: { ...logo },
          }
        : state.channelLogos,
    })),

  removeLogo: (logoId) =>
    set((state) => {
      const newLogos = { ...state.logos };
      const newChannelLogos = { ...state.channelLogos };
      delete newLogos[logoId];
      delete newChannelLogos[logoId];
      return {
        logos: newLogos,
        channelLogos: newChannelLogos,
      };
    }),

  fetchLogos: async (pageSize = 100) => {
    set({ isLoading: true, error: null });
    try {
      const response = await api.getLogos({ page_size: pageSize });

      const logos = getLogosArray(response);

      set((state) => ({
        logos: {
          ...state.logos,
          ...logos.reduce((acc, logo) => {
            acc[logo.id] = { ...logo };
            return acc;
          }, {}),
        },
        isLoading: false,
      }));
      return response;
    } catch (error) {
      console.error('Failed to fetch logos:', error);
      set({ error: 'Failed to load logos.', isLoading: false });
      throw error;
    }
  },

  fetchAllLogos: async (force = false) => {
    const { isLoading, hasLoadedAll, logos } = get();

    if (
      !force &&
      (isLoading || (hasLoadedAll && Object.keys(logos).length > 0))
    ) {
      return Object.values(logos);
    }

    set({ isLoading: true, error: null });
    try {

      const response = await api.getLogos({ no_pagination: 'true' });

      const logosArray = getLogosArray(response);

      set({
        logos: logosArray.reduce((acc, logo) => {
          acc[logo.id] = { ...logo };
          return acc;
        }, {}),
        hasLoadedAll: true,
        isLoading: false,
      });
      return logosArray;
    } catch (error) {
      console.error('Failed to fetch all logos:', error);
      set({ error: 'Failed to load all logos.', isLoading: false });
      throw error;
    }
  },

  fetchUsedLogos: async (pageSize = 100) => {
    set({ isLoading: true, error: null });
    try {

      const response = await api.getLogos({
        used: 'true',
        page_size: pageSize,
      });

      const logos = getLogosArray(response);

      set((state) => ({
        logos: {
          ...state.logos,
          ...logos.reduce((acc, logo) => {
            acc[logo.id] = { ...logo };
            return acc;
          }, {}),
        },
        isLoading: false,
      }));
      return response;
    } catch (error) {
      console.error('Failed to fetch used logos:', error);
      set({ error: 'Failed to load used logos.', isLoading: false });
      throw error;
    }
  },

  fetchChannelAssignableLogos: async () => {
    const { hasLoadedChannelLogos, channelLogos } = get();

    if (hasLoadedChannelLogos && Object.keys(channelLogos).length > 0) {
      return Object.values(channelLogos);
    }

    const logos = await get().fetchAllLogos();

    set({
      channelLogos: logos.reduce((acc, logo) => {
        acc[logo.id] = { ...logo };
        return acc;
      }, {}),
      hasLoadedChannelLogos: true,
    });

    return logos;
  },

  fetchLogosByIds: async (logoIds) => {
    try {

      const missingIds = logoIds.filter((id) => !get().logos[id]);
      if (missingIds.length === 0) return [];

      const response = await api.getLogosByIds(missingIds);

      const logos = getLogosArray(response);

      set((state) => ({
        logos: {
          ...state.logos,
          ...logos.reduce((acc, logo) => {
            acc[logo.id] = { ...logo };
            return acc;
          }, {}),
        },
      }));
      return logos;
    } catch (error) {
      console.error('Failed to fetch logos by IDs:', error);
      throw error;
    }
  },

  fetchLogosInBackground: async () => {
    set({ backgroundLoading: true });
    try {

      let page = 1;
      const pageSize = 200;
      let hasMore = true;

      while (hasMore) {
        const response = await api.getLogos({ page, page_size: pageSize });

        set((state) => ({
          logos: {
            ...state.logos,
            ...response.results.reduce((acc, logo) => {
              acc[logo.id] = { ...logo };
              return acc;
            }, {}),
          },
        }));

        hasMore = !!response.next;
        page++;

        if (hasMore) {
          await new Promise((resolve) => setTimeout(resolve, 100));
        }
      }
    } catch (error) {
      console.error('Background logo loading failed:', error);

    } finally {
      set({ backgroundLoading: false });
    }
  },

  backgroundLoadAllLogos: async () => {
    const { backgroundLoading, hasLoadedAll } = get();

    if (backgroundLoading || hasLoadedAll) {
      return;
    }

    set({ backgroundLoading: true });

    setTimeout(async () => {
      try {

        const response = await api.getLogos({ no_pagination: 'true' });
        const logosArray = getLogosArray(response);

        const chunkSize = 1000;
        const logoObject = {};

        for (let i = 0; i < logosArray.length; i += chunkSize) {
          const chunk = logosArray.slice(i, i + chunkSize);
          chunk.forEach((logo) => {
            logoObject[logo.id] = { ...logo };
          });

          if (i + chunkSize < logosArray.length) {
            await new Promise((resolve) => setTimeout(resolve, 0));
          }
        }

        set({
          logos: logoObject,
          hasLoadedAll: true,
          backgroundLoading: false,
        });
      } catch (error) {
        console.error('Background all logos loading failed:', error);
        set({ backgroundLoading: false });
      }
    }, 0);
  },

  backgroundLoadChannelLogos: async () => {
    const { backgroundLoading, channelLogos, hasLoadedChannelLogos } = get();

    if (
      backgroundLoading ||
      hasLoadedChannelLogos ||
      Object.keys(channelLogos).length > 100
    ) {
      return;
    }

    set({ backgroundLoading: true });
    try {
      console.log('Background loading channel logos...');
      await get().fetchChannelAssignableLogos();
      console.log(
        `Background loaded ${Object.keys(get().channelLogos).length} channel logos`
      );
    } catch (error) {
      console.error('Background channel logo loading failed:', error);

    } finally {
      set({ backgroundLoading: false });
    }
  },

  startBackgroundLoading: () => {

    setTimeout(() => {

      get()
        .backgroundLoadAllLogos()
        .catch((error) => {
          console.error('Background logo loading failed:', error);
        });
    }, 3000);
  },

  getLogoById: (logoId) => {
    return get().logos[logoId] || null;
  },

  hasLogo: (logoId) => {
    return !!get().logos[logoId];
  },

  getLogosCount: () => {
    return Object.keys(get().logos).length;
  },

  needsAllLogos: () => {
    const state = get();
    return !state.hasLoadedAll || Object.keys(state.logos).length === 0;
  },
}));

export default useLogosStore;
