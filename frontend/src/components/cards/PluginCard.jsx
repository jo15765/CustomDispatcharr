import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  ActionIcon,
  Button,
  Card,
  Group,
  Menu,
  Text,
  Tooltip,
} from '@mantine/core';
import { Ban, Check, ExternalLink, FlaskConical, MoreHorizontal, Pin, PinOff, Power, RefreshCw, Trash2 } from 'lucide-react';
import PluginHeader from '../PluginHeader.jsx';
import useAuthStore from '../../store/auth.jsx';
import { needsCapabilityAck } from '../../store/plugins.jsx';

const EMPTY_PINNED_PLUGINS = [];

const InstallStatusIndicator = ({ plugin }) => {
  let Icon = null;
  let color;
  let label;

  if (plugin.is_managed && plugin.installed_version_is_prerelease) {
    Icon = plugin.deprecated ? Ban : FlaskConical;
    color = plugin.deprecated ? 'var(--mantine-color-red-6)' : 'var(--mantine-color-gray-5)';
    label = plugin.deprecated
      ? 'Prerelease installed (deprecated)'
      : 'Prerelease installed';
  } else if (plugin.update_available) {
    Icon = plugin.deprecated ? Ban : RefreshCw;
    color = plugin.deprecated ? 'var(--mantine-color-red-6)' : 'var(--mantine-color-yellow-6)';
    label = plugin.deprecated
      ? `Update available: v${plugin.latest_version} (deprecated)`
      : `Update available: v${plugin.latest_version}`;
  } else if (plugin.is_managed) {
    Icon = plugin.deprecated ? Ban : Check;
    color = plugin.deprecated ? 'var(--mantine-color-orange-6)' : 'var(--mantine-color-green-6)';
    label = plugin.deprecated ? 'Installed (deprecated)' : 'Installed and up to date';
  }

  if (!Icon) return null;
  return (
    <Tooltip label={label}>
      <span aria-label={label} style={{ display: 'flex', flexShrink: 0 }}>
        <Icon size={12} color={color} />
      </span>
    </Tooltip>
  );
};

const PluginCard = ({
  plugin,
  onToggleEnabled,
  onRequireTrust,
  onRequestDelete,
  onAuthorClick,
}) => {
  const navigate = useNavigate();
  const [enabled, setEnabled] = useState(!!plugin.enabled);
  const pinnedPlugins = useAuthStore(
    (s) => s.user?.custom_properties?.pinnedPlugins || EMPTY_PINNED_PLUGINS
  );
  const togglePinnedPlugin = useAuthStore((s) => s.togglePinnedPlugin);
  const pinned = pinnedPlugins.includes(plugin.key);

  React.useEffect(() => {
    setEnabled(!!plugin.enabled);
  }, [plugin.enabled]);

  const missing = plugin.missing;

  const openPlugin = () => {
    if (plugin.page) navigate(`/plugin-pages/${plugin.key}`);
    else navigate(`/plugins/${plugin.key}`);
  };

  const handleEnableChange = async () => {
    const next = !enabled;
    let acknowledgeCapabilities = [];
    if (next && needsCapabilityAck(plugin) && onRequireTrust) {
      const ok = await onRequireTrust(plugin);
      if (!ok) {
        setEnabled(false);
        return;
      }
      acknowledgeCapabilities = (plugin.capabilities || []).map((capability) => capability.id);
    }
    const previous = enabled;
    setEnabled(next);
    try {
      const resp = await onToggleEnabled(plugin.key, next, acknowledgeCapabilities);
      if (!resp?.success) {
        setEnabled(previous);
      }
    } catch {
      setEnabled(previous);
    }
  };

  return (
    <Card
      shadow="sm"
      radius="md"
      withBorder
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        minHeight: 220,
        backgroundColor: '#27272A',
        opacity: !missing && enabled ? 1 : 0.6,
      }}
    >
      {}
      <div style={{ position: 'relative', marginBottom: 'var(--mantine-spacing-xs)' }}>
        <PluginHeader
          plugin={plugin}
          onClick={openPlugin}
          onAuthorClick={onAuthorClick}
          hideLinks
          titleRightPadding={24}
          sourceRepoName={plugin.is_managed ? plugin.source_repo_name : undefined}
          metadataTrailing={<InstallStatusIndicator plugin={plugin} />}
        />
        <Group gap={4} wrap="nowrap" align="center" style={{ position: 'absolute', top: 0, right: 0, height: 20 }}>
          <Menu position="bottom-end" withinPortal>
            <Menu.Target>
              <ActionIcon variant="subtle" color="gray" size="sm" aria-label={`${plugin.name} actions`}>
                <MoreHorizontal size={16} />
              </ActionIcon>
            </Menu.Target>
            <Menu.Dropdown>
              <Menu.Item leftSection={pinned ? <PinOff size={14} /> : <Pin size={14} />} onClick={() => togglePinnedPlugin(plugin.key)}>
                {pinned ? 'Unpin from sidebar' : 'Pin to sidebar'}
              </Menu.Item>
            </Menu.Dropdown>
          </Menu>
        </Group>
      </div>

      {}
      <div style={{ overflow: 'hidden' }}>
        <Text size="sm" c="dimmed" lineClamp={3} mb={0}>
          {plugin.description}
        </Text>
      </div>

      {}
      {(missing || plugin.legacy) && (
        <Text size="xs" c={missing ? 'red' : 'yellow'} mt="xs">
          {missing
            ? 'Missing plugin files. Re-import or delete this entry.'
            : 'Please update or ask the developer to add plugin.json.'}
        </Text>
      )}

      {}
      <Group justify="space-between" mt="auto" pt="sm" gap="xs">
        {(!enabled || missing) && <Text size="xs" c="dimmed">Disabled</Text>}
        <Group gap="xs" justify="flex-end" style={{ marginLeft: 'auto' }}>
        <Button
          size="xs"
          variant="default"
          leftSection={<ExternalLink size={14} />}
          onClick={openPlugin}
        >
          Open
        </Button>
        {enabled && !missing && (
          <Button
            size="xs"
            variant="light"
            color="gray"
            leftSection={<Power size={14} />}
            onClick={handleEnableChange}
          >
            Disable
          </Button>
        )}
        {}
        {plugin.update_available && (
          <Button
            size="xs"
            variant="light"
            color="yellow"
            leftSection={<RefreshCw size={14} />}
            onClick={() => navigate(`/plugins/${plugin.key}`)}
          >
            Update
          </Button>
        )}
        <Button
          size="xs"
          variant="light"
          color="red"
          leftSection={<Trash2 size={14} />}
          onClick={() => onRequestDelete && onRequestDelete(plugin)}
        >
          Uninstall
        </Button>
        </Group>
      </Group>
    </Card>
  );
};

export default PluginCard;
