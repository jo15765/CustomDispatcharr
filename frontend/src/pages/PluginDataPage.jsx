import { useCallback, useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  ActionIcon,
  Badge,
  Button,
  Group,
  Image,
  Modal,
  Pagination,
  Paper,
  ScrollArea,
  Select,
  SimpleGrid,
  Stack,
  Table,
  Tabs,
  Text,
  Title,
  Tooltip,
} from '@mantine/core';
import dayjs from 'dayjs';
import relativeTime from 'dayjs/plugin/relativeTime';
import utc from 'dayjs/plugin/utc';
import PluginFieldList from '../components/PluginFieldList.jsx';
import { usePluginStore } from '../store/plugins';
import { getConfirmationDetails } from '../utils/cards/PluginCardUtils';
import { showNotification } from '../utils/notificationUtils';
import { needsCapabilityAck } from '../store/plugins';
import { runPluginAction, setPluginEnabled, updatePluginSettings } from '../utils/pages/PluginsUtils';

dayjs.extend(relativeTime);
dayjs.extend(utc);

const PAGE_SIZE = 25;
const TIME_KEYS = new Set(['started', 'ended', 'occurred', 'last_seen']);
const NUMBER_KEYS = new Set([
  'sessions',
  'channels',
  'addresses',
  'minutes',
  'bytes',
  'duration',
  'watching',
  'seconds',
]);

const rawValue = (row, key, index) => {
  if (row && typeof row === 'object' && !Array.isArray(row)) return row[key];
  if (Array.isArray(row)) return row[index];
  return undefined;
};

const parseStamp = (value) => {
  if (typeof value !== 'string') return null;
  const match = value.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::(\d{2}))?/);
  if (!match) return null;
  return dayjs.utc(`${match[1]}T${match[2]}:${match[3] || '00'}Z`);
};

const TimeText = ({ value }) => {
  const stamp = parseStamp(value);
  if (!stamp) return value || '—';
  return (
    <Tooltip label={`${stamp.format('YYYY-MM-DD HH:mm')} UTC`}>
      <Text span size="sm">{stamp.fromNow()}</Text>
    </Tooltip>
  );
};

const PluginEnableBar = ({ plugin }) => {
  const [busy, setBusy] = useState(false);
  if (plugin.enabled) return null;

  const enable = async () => {
    setBusy(true);
    try {
      let acknowledgeCapabilities = [];
      if (needsCapabilityAck(plugin)) {
        const ok = await usePluginStore.getState().requestEnableConfirmation(plugin);
        if (!ok) return;
        acknowledgeCapabilities = (plugin.capabilities || []).map((capability) => capability.id);
      }
      const response = await setPluginEnabled(plugin.key, true, acknowledgeCapabilities);
      if (response?.success) {
        usePluginStore.getState().updatePlugin(
          plugin.key,
          response.plugin || { enabled: true, ever_enabled: true }
        );
        showNotification({ title: plugin.name, message: 'Enabled', color: 'green' });
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <Paper withBorder p="sm" radius="sm">
      <Group justify="space-between" align="center">
        <Text size="sm">This plugin is off. Enable it here, then change the settings on this page.</Text>
        <Button onClick={enable} loading={busy}>Enable</Button>
      </Group>
    </Paper>
  );
};

const HelpButton = ({ sections }) => {
  const [opened, setOpened] = useState(false);
  const [topic, setTopic] = useState(sections?.[0]?.title || '');
  if (!sections?.length) return null;
  const current = sections.find((section) => section.title === topic) || sections[0];

  return (
    <>
      <Tooltip label="Help">
        <ActionIcon
          variant="default"
          radius="xl"
          size={34}
          aria-label="Help"
          onClick={() => {
            setTopic(sections[0].title);
            setOpened(true);
          }}
        >
          <Text fw={700} size="md" lh={1}>?</Text>
        </ActionIcon>
      </Tooltip>
      <Modal
        opened={opened}
        onClose={() => setOpened(false)}
        title="Help"
        size="xl"
      >
        <Group align="flex-start" wrap="nowrap" gap="lg">
          <Stack gap={4} miw={200}>
            {sections.map((section) => (
              <Button
                key={section.title}
                variant={section.title === current.title ? 'light' : 'subtle'}
                color="gray"
                justify="flex-start"
                size="sm"
                onClick={() => setTopic(section.title)}
              >
                {section.title}
              </Button>
            ))}
          </Stack>
          <ScrollArea h={460} flex={1} offsetScrollbars>
            <Stack gap="sm">
              <Text fw={600}>{current.title}</Text>
              {current.body.split(/\n\n+/).map((paragraph) => (
                <Text key={paragraph} size="sm" style={{ whiteSpace: 'pre-wrap' }}>
                  {paragraph}
                </Text>
              ))}
            </Stack>
          </ScrollArea>
        </Group>
      </Modal>
    </>
  );
};

const CellValue = ({ columnKey, value }) => {
  if (value === null || value === undefined || value === '') return '—';
  const text = String(value);
  if (text === 'still watching' || text === 'open') {
    return (
      <Badge size="sm" variant="light" color="green">
        Watching
      </Badge>
    );
  }
  if (TIME_KEYS.has(columnKey)) return <TimeText value={text} />;
  return text;
};

const SETTINGS_TAB = 'settings';

const hasConfigurableFields = (plugin) => (plugin?.fields || []).some(
  (field) => field?.id && field.type !== 'info' && field.type !== 'section'
);

const PluginTablePage = ({ plugin }) => {
  const page = plugin?.page;
  const views = page?.views || [];
  const accountFilter = page?.account_filter;
  const cache = useRef(new Map());
  const request = useRef(0);
  const hasSettings = hasConfigurableFields(plugin);
  const settingsLabel = (plugin?.fields || []).some((field) => field.id === 'storage')
    ? 'Storage'
    : 'Settings';
  const [viewId, setViewId] = useState(views[0]?.id || (hasSettings ? SETTINGS_TAB : ''));
  const [username, setUsername] = useState('all');
  const [accounts, setAccounts] = useState([]);
  const [rows, setRows] = useState([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [tablePage, setTablePage] = useState(1);

  const showingSettings = hasSettings && viewId === SETTINGS_TAB;
  const view = showingSettings ? null : (views.find((item) => item.id === viewId) || views[0]);
  const account = accounts.find((item) => item.username === username);

  const loadAccounts = useCallback(async () => {
    if (!plugin || !accountFilter?.action) return;
    const response = await runPluginAction(plugin.key, accountFilter.action);
    if (response?.success) {
      setAccounts(Array.isArray(response.result?.rows) ? response.result.rows : []);
    }
  }, [plugin, accountFilter?.action]);

  const load = useCallback(async (force = false) => {
    if (!plugin || !view || showingSettings) return;
    const cacheKey = `${plugin.key}|${view.id}|${username}`;
    if (!force && cache.current.has(cacheKey)) {
      const hit = cache.current.get(cacheKey);
      setRows(hit.rows);
      setError(hit.error);
      setLoading(false);
      return;
    }
    const ticket = ++request.current;
    setLoading(true);
    setError('');
    const params = username !== 'all' ? { username } : {};
    const response = await runPluginAction(plugin.key, view.action, params);
    if (ticket !== request.current) return;
    setLoading(false);
    if (response?.success) {
      const nextRows = Array.isArray(response.result?.rows) ? response.result.rows : [];
      cache.current.set(cacheKey, { rows: nextRows, error: '' });
      setRows(nextRows);
      return;
    }
    const message = response?.error || response?.result?.message || 'Could not load this view';
    cache.current.set(cacheKey, { rows: [], error: message });
    setRows([]);
    setError(message);
  }, [plugin, view, username, showingSettings]);

  useEffect(() => {
    if (viewId === SETTINGS_TAB) return;
    if (views.length && !views.some((item) => item.id === viewId)) {
      setViewId(views[0].id);
    }
  }, [views, viewId]);

  useEffect(() => {
    setTablePage(1);
  }, [view?.id, username]);

  useEffect(() => {
    loadAccounts();
  }, [loadAccounts]);

  useEffect(() => {
    load(false);
  }, [load]);

  const refresh = () => {
    if (!plugin) return;
    const prefix = `${plugin.key}|`;
    for (const cacheKey of cache.current.keys()) {
      if (cacheKey.startsWith(prefix)) cache.current.delete(cacheKey);
    }
    loadAccounts();
    load(true);
  };

  const columns = view?.columns?.length
    ? view.columns
    : Object.keys(rows[0] || {}).map((columnKey) => ({ key: columnKey, label: columnKey }));
  const pageCount = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const visibleRows = rows.slice((tablePage - 1) * PAGE_SIZE, tablePage * PAGE_SIZE);
  const emptyMessage = username !== 'all'
    ? 'No sessions for this account yet.'
    : 'Nothing recorded yet.';

  return (
    <Stack gap="md" p="md">
      {plugin.logo_url && (
        <Image src={plugin.logo_url} alt="" radius="md" mah={200} fit="cover" />
      )}
      <Group justify="space-between" align="flex-end">
        <div>
          <Title order={2}>{page.title}</Title>
          <Text size="sm" c="dimmed">{plugin.name}</Text>
        </div>
        <Group align="flex-end">
          <HelpButton sections={page.help} />
          {accountFilter && (
            <Select
              label={accountFilter.label || 'Account'}
              searchable
              value={username}
              onChange={(value) => setUsername(value || 'all')}
              data={[
                { value: 'all', label: 'All accounts' },
                ...accounts.map((item) => ({
                  value: item.username,
                  label: item.username,
                })),
              ]}
              w={260}
            />
          )}
          <Button onClick={refresh} loading={loading}>
            Refresh
          </Button>
        </Group>
      </Group>

      <PluginEnableBar plugin={plugin} />

      {account && (
        <SimpleGrid cols={{ base: 2, sm: 3, md: 6 }}>
          {[
            ['Watching now', account.watching],
            ['Sessions', account.sessions],
            ['Channels', account.channels],
            ['Addresses', account.addresses],
            ['Time watched', account.watched],
            ['Last seen', account.last_seen],
          ].map(([label, value]) => (
            <Paper key={label} withBorder p="sm" radius="sm">
              <Text size="xs" c="dimmed">{label}</Text>
              <Text fw={600}>
                {label === 'Last seen' ? <TimeText value={value} /> : (value ?? '—')}
              </Text>
            </Paper>
          ))}
        </SimpleGrid>
      )}

      <Tabs value={showingSettings ? SETTINGS_TAB : view?.id} onChange={setViewId}>
        <Tabs.List>
          {views.map((item) => (
            <Tabs.Tab key={item.id} value={item.id}>
              {item.label}
            </Tabs.Tab>
          ))}
          {hasSettings && (
            <Tabs.Tab value={SETTINGS_TAB}>{settingsLabel}</Tabs.Tab>
          )}
        </Tabs.List>
      </Tabs>

      {showingSettings && <PluginSettingsForm plugin={plugin} presentation="accordion" />}

      {!showingSettings && error && <Text c="red">{error}</Text>}

      {!showingSettings && !error && rows.length === 0 && !loading && (
        <Text c="dimmed" size="sm">{emptyMessage}</Text>
      )}
      {!showingSettings && !error && rows.length === 0 && loading && (
        <Text c="dimmed" size="sm">Loading…</Text>
      )}

      {!showingSettings && rows.length > 0 && (
        <Stack gap="sm">
          <Table.ScrollContainer minWidth={720} maxHeight={520}>
            <Table stickyHeader striped highlightOnHover withTableBorder>
              <Table.Thead>
                <Table.Tr>
                  {columns.map((column) => (
                    <Table.Th
                      key={column.key}
                      style={{ textAlign: NUMBER_KEYS.has(column.key) ? 'right' : undefined }}
                    >
                      {column.label}
                    </Table.Th>
                  ))}
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {visibleRows.map((row, rowIndex) => (
                  <Table.Tr key={`${tablePage}-${rowIndex}`}>
                    {columns.map((column, columnIndex) => (
                      <Table.Td
                        key={column.key}
                        style={{ textAlign: NUMBER_KEYS.has(column.key) ? 'right' : undefined }}
                      >
                        <CellValue
                          columnKey={column.key}
                          value={rawValue(row, column.key, columnIndex)}
                        />
                      </Table.Td>
                    ))}
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
          <Group justify="space-between">
            <Text size="xs" c="dimmed">
              {(tablePage - 1) * PAGE_SIZE + 1}
              –
              {Math.min(tablePage * PAGE_SIZE, rows.length)}
              {' of '}
              {rows.length}
            </Text>
            {pageCount > 1 && (
              <Pagination
                value={tablePage}
                onChange={setTablePage}
                total={pageCount}
                size="sm"
              />
            )}
          </Group>
        </Stack>
      )}
    </Stack>
  );
};

const PluginSettingsForm = ({ plugin, presentation = 'tabs' }) => {
  const [settings, setSettings] = useState(plugin.settings || {});
  const [saving, setSaving] = useState(false);
  const [runningId, setRunningId] = useState('');
  const [result, setResult] = useState('');

  useEffect(() => {
    setSettings(plugin.settings || {});
  }, [plugin.key]);

  const actions = (plugin.actions || []).filter(
    (action) => !action.hidden && !(action.events || []).length
  );

  const save = async (next = settings) => {
    setSaving(true);
    try {
      const saved = await updatePluginSettings(plugin.key, next);
      if (saved) {
        usePluginStore.getState().updatePlugin(plugin.key, { settings: next });
        showNotification({ title: 'Saved', message: `${plugin.name} settings updated`, color: 'green' });
        return true;
      }
      showNotification({ title: plugin.name, message: 'Could not save settings', color: 'red' });
    } catch (error) {
      showNotification({
        title: plugin.name,
        message: error?.message || 'Could not save settings',
        color: 'red',
      });
    } finally {
      setSaving(false);
    }
    return false;
  };

  const run = async (action) => {
    const confirm = getConfirmationDetails(action, plugin, settings);
    if (confirm.requireConfirm && !window.confirm(`${confirm.confirmTitle}\n\n${confirm.confirmMessage}`)) {
      return;
    }
    setRunningId(action.id);
    setResult('');
    await updatePluginSettings(plugin.key, settings);
    usePluginStore.getState().updatePlugin(plugin.key, { settings });
    const response = await runPluginAction(plugin.key, action.id);
    setRunningId('');
    if (response?.status === 'started') {
      const message = `${action.label} started`;
      setResult(message);
      showNotification({ title: plugin.name, message, color: 'blue' });
      return;
    }
    if (response?.success) {
      const message = response.result?.message || `${action.label} finished`;
      setResult(typeof message === 'string' ? message : `${action.label} finished`);
      showNotification({ title: plugin.name, message: action.label, color: 'green' });
      return;
    }
    const message = response?.error || response?.result?.message || 'The action failed';
    setResult(String(message));
    showNotification({ title: plugin.name, message: String(message), color: 'red' });
  };

  return (
    <Stack gap="md">
      <PluginFieldList
        plugin={plugin}
        settings={settings}
        updateField={(id, value) => setSettings((current) => ({ ...current, [id]: value }))}
        presentation={presentation}
        toolbar={(
          <Group>
            <Button onClick={() => save()} loading={saving}>Save</Button>
            {actions.map((action) => (
              <Button
                key={action.id}
                variant={action.button_variant || 'light'}
                color={action.button_color}
                loading={runningId === action.id}
                onClick={() => run(action)}
              >
                {action.button_label || action.label}
              </Button>
            ))}
          </Group>
        )}
      />
      {result && (
        <Paper withBorder p="sm" radius="sm">
          <Text size="sm" style={{ whiteSpace: 'pre-wrap' }}>{result}</Text>
        </Paper>
      )}
    </Stack>
  );
};

const PluginSettingsPage = ({ plugin }) => {
  const page = plugin.page;

  return (
    <Stack gap="md" p="md">
      {plugin.logo_url && (
        <Image src={plugin.logo_url} alt="" radius="md" mah={200} fit="cover" />
      )}
      <Group justify="space-between" align="flex-start" wrap="nowrap">
        <div>
          <Title order={2}>{page.title || plugin.name}</Title>
          {plugin.description && <Text size="sm" c="dimmed" mt={4}>{plugin.description}</Text>}
        </div>
        <HelpButton sections={page.help} />
      </Group>
      <PluginEnableBar plugin={plugin} />
      <PluginSettingsForm plugin={plugin} />
    </Stack>
  );
};

const PluginDataPage = () => {
  const { key } = useParams();
  const plugin = usePluginStore((state) => state.plugins.find((item) => item.key === key));
  if (!plugin) return <Text c="dimmed" p="md">This plugin is not installed.</Text>;
  if (!plugin.page) return <Text c="dimmed" p="md">{plugin.name} does not declare a page.</Text>;
  if (plugin.page.layout === 'settings') return <PluginSettingsPage plugin={plugin} />;
  return <PluginTablePage plugin={plugin} />;
};

export default PluginDataPage;
