import { create } from 'zustand';

const useWarningsStore = create((set, get) => ({

  suppressedWarnings: {},

  actionPreferences: {},

  isWarningSuppressed: (actionKey) => {
    const state = get();
    return state.suppressedWarnings[actionKey] === true;
  },

  suppressWarning: (actionKey, suppressed = true) => {
    set((state) => ({
      suppressedWarnings: {
        ...state.suppressedWarnings,
        [actionKey]: suppressed,
      },
    }));
  },

  setActionPreference: (actionKey, preference) => {
    if (!actionKey || !preference || typeof preference !== 'object') {
      return;
    }
    set((state) => ({
      actionPreferences: {
        ...state.actionPreferences,
        [actionKey]: {
          ...(state.actionPreferences[actionKey] || {}),
          ...preference,
        },
      },
    }));
  },

  getActionPreference: (actionKey, key, defaultValue = false) => {
    const prefs = get().actionPreferences[actionKey];
    if (!prefs || !(key in prefs)) {
      return defaultValue;
    }
    return prefs[key];
  },

  resetSuppressions: () => {
    set({ suppressedWarnings: {}, actionPreferences: {} });
  },
}));

export default useWarningsStore;
