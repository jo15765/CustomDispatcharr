import { create } from 'zustand';
import API from '../api';

export function refreshAfterPluginAction(result) {
  if (!['ui', 'plugin'].includes(result?._dispatcharr?.refresh)) return;
  return usePluginStore.getState().fetchPlugins();
}

export function needsCapabilityAck(plugin) {
  if (!plugin) return true;
  const acked = new Set(plugin.acknowledged_capabilities || []);
  return (plugin.capabilities || []).some((c) => !acked.has(c.id));
}

export const usePluginStore = create((set, get) => ({
  plugins: [],
  loading: false,
  error: null,

  repos: [],
  availablePlugins: [],
  reposLoading: false,
  availableLoading: false,
  reposError: null,
  availableError: null,

  pluginTasks: {},

  startPluginTask: (taskId, { pluginKey, plugin, actionId, actionLabel }) => {
    set((state) => ({
      pluginTasks: {
        ...state.pluginTasks,
        [taskId]: {
          pluginKey, plugin, actionId, actionLabel,
          status: 'running', percent: null, message: null,
          startedAt: null, updatedAt: null,
        },
      },
    }));
  },

  updatePluginTaskProgress: (taskId, { percent, message, updatedAt }) => {
    set((state) => {
      if (!state.pluginTasks[taskId]) return state;
      return {
        pluginTasks: {
          ...state.pluginTasks,
          [taskId]: {
            ...state.pluginTasks[taskId],
            percent, message,
            startedAt: state.pluginTasks[taskId].startedAt ?? updatedAt,
            updatedAt: updatedAt ?? state.pluginTasks[taskId].updatedAt,
          },
        },
      };
    });
  },

  completePluginTask: (taskId, { status, result, error, updatedAt }) => {
    set((state) => {
      if (!state.pluginTasks[taskId]) return state;
      return {
        pluginTasks: {
          ...state.pluginTasks,
          [taskId]: {
            ...state.pluginTasks[taskId],
            status, result, error,
            startedAt: state.pluginTasks[taskId].startedAt ?? updatedAt,
            updatedAt: updatedAt ?? state.pluginTasks[taskId].updatedAt,
          },
        },
      };
    });
  },

  hydratePluginTasks: (pluginKey, pluginName, tasks) => {
    if (!Array.isArray(tasks) || tasks.length === 0) return;
    set((state) => {
      const next = { ...state.pluginTasks };
      for (const t of tasks) {
        if (!t || typeof t.task_id !== 'string' || !t.task_id.trim() || !(t.action_id || t.action_label)) continue;
        if (next[t.task_id]) {
          if (!next[t.task_id].trigger && t.trigger) {
            next[t.task_id] = { ...next[t.task_id], trigger: t.trigger };
          }
          continue;
        }
        next[t.task_id] = {
          pluginKey,
          plugin: pluginName,
          actionId: t.action_id,
          actionLabel: t.action_label || t.action_id,
          trigger: t.trigger || 'unknown',
          status: t.status,
          percent: t.percent,
          message: t.message,
          result: t.result,
          error: t.error,
          startedAt: t.startedAt,
          updatedAt: t.updatedAt,
        };
      }
      return { pluginTasks: next };
    });
  },

  fetchPlugins: async () => {
    set({ loading: true, error: null });
    try {
      const response = await API.getPlugins();
      set({ plugins: response || [], loading: false });
    } catch (error) {
      set({ error, loading: false });
    }
  },

  updatePlugin: (key, updates) => {
    set((state) => ({
      plugins: state.plugins.map((p) =>
        p.key === key ? { ...p, ...updates } : p
      ),
    }));
  },

  enableConfirm: { opened: false, plugin: null, purpose: 'enable', resolve: null },

  requestEnableConfirmation: (plugin, purpose = 'enable') => {
    return new Promise((resolve) => {
      set({ enableConfirm: { opened: true, plugin, purpose, resolve } });
    });
  },

  resolveEnableConfirmation: (confirmed) => {
    const { resolve } = get().enableConfirm;
    set({ enableConfirm: { opened: false, plugin: null, purpose: 'enable', resolve: null } });
    if (resolve) resolve(confirmed);
  },

  addPlugin: (plugin) => {
    set((state) => ({ plugins: [...state.plugins, plugin] }));
  },

  removePlugin: (key) => {
    set((state) => ({
      plugins: state.plugins.filter((p) => p.key !== key),
    }));
  },

  invalidatePlugins: () => {
    set({ plugins: [] });
    get().fetchPlugins();
  },

  fetchRepos: async () => {
    set({ reposLoading: true, reposError: null });
    try {
      const repos = await API.getPluginRepos();
      set({ repos: repos || [], reposLoading: false });
    } catch (reposError) {
      set({ reposError, reposLoading: false });
    }
  },

  addRepo: async (data) => {
    const repo = await API.addPluginRepo(data);
    set((state) => ({ repos: [...state.repos, repo] }));
    return repo;
  },

  removeRepo: async (id) => {
    await API.deletePluginRepo(id);
    set((state) => ({ repos: state.repos.filter((r) => r.id !== id) }));
  },

  updateRepo: async (id, data) => {
    const updated = await API.updatePluginRepo(id, data);
    if (updated) {
      set((state) => ({
        repos: state.repos.map((r) => (r.id === id ? updated : r)),
      }));
    }
    return updated;
  },

  refreshRepo: async (id) => {
    const updated = await API.refreshPluginRepo(id);
    if (updated) {
      set((state) => ({
        repos: state.repos.map((r) => (r.id === id ? updated : r)),
      }));
    }
    return updated;
  },

  checkForUpdates: async () => {
    await get().fetchRepos();
    const results = await Promise.allSettled(
      get().repos.map((repo) => get().refreshRepo(repo.id))
    );
    await Promise.all([get().fetchAvailablePlugins(), get().fetchPlugins()]);
    if (results.some((result) => result.status === 'rejected')) {
      throw new Error('Some plugin repositories failed to refresh');
    }
  },

  fetchAvailablePlugins: async () => {
    set({ availableLoading: true, availableError: null });
    try {
      const plugins = await API.getAvailablePlugins();
      set({ availablePlugins: plugins || [], availableLoading: false });
    } catch (availableError) {
      set({ availableError, availableLoading: false });
    }
  },

  installPlugin: async ({ repo_id, slug, version, download_url, sha256, min_dispatcharr_version, max_dispatcharr_version, prerelease, acknowledge_capabilities, deny_capabilities }) => {
    const result = await API.installPluginFromRepo({
      repo_id,
      slug,
      version,
      download_url,
      sha256,
      min_dispatcharr_version,
      max_dispatcharr_version,
      prerelease: prerelease === true,
      acknowledge_capabilities,
      deny_capabilities: deny_capabilities === true,
    });
    if (result?.success) {
      await get().fetchAvailablePlugins();
      await get().fetchPlugins();
    }
    return result;
  },
}));
