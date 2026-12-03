
export const buildPluginsNavEntries = (plugins = [], pinnedKeys = []) => {
  const pinned = plugins
    .filter((p) => !p.missing && pinnedKeys.includes(p.key))
    .map((p) => ({
      id: p.key,
      label: p.name,
      logoUrl: p.logo_url,
      path: `/plugins/${p.key}`,
      updateAvailable: p.install_status === 'update_available',
    }))
    .sort((a, b) => pinnedKeys.indexOf(a.id) - pinnedKeys.indexOf(b.id));

  return {
    findPlugins: { id: '__find-plugins', label: 'Find Plugins', path: '/plugins/browse' },
    pinned,
  };
};

export const buildPluginPageEntries = (plugins = []) =>
  plugins
    .filter((plugin) => {
      const page = plugin.page;
      if (!plugin.enabled || plugin.missing || !page?.title) return false;
      if (page.layout === 'settings') return true;
      return !!page.views?.length;
    })
    .map((plugin) => ({
      id: plugin.key,
      label: plugin.page.title,
      logoUrl: plugin.logo_url,
      path: `/plugin-pages/${plugin.key}`,
    }))
    .sort((a, b) => a.label.localeCompare(b.label));
