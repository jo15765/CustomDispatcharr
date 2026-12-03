import React, {
  Suspense,
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  ActionIcon,
  Alert,
  Box,
  Button,
  Checkbox,
  Divider,
  Flex,
  Loader,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { CircleCheck, CircleX, Info, Settings as Cog } from 'lucide-react';
import GroupConfigureModal from './GroupConfigureModal';
import useChannelsStore from '../../store/channels';
import useStreamProfilesStore from '../../store/streamProfiles';
import { useChannelLogoSelection } from '../../hooks/useSmartLogos';
import OrphanCleanupControl from './AutoSyncOrphanCleanup.jsx';
import AutoSyncBasic from './AutoSyncBasic.jsx';
import ErrorBoundary from '../ErrorBoundary.jsx';
import { computeRangeOverlapsFor } from '../../utils/forms/AutoSyncBasicUtils.js';
const AutoSyncAdvanced = React.lazy(() => import('./AutoSyncAdvanced.jsx'));
const LogoForm = React.lazy(() => import('./Logo.jsx'));
import {
  abortTimers,
  computeAutoSyncStart,
  getChannelsInRange,
  getEPGs,
  getRegexOptions,
  getStreamsRegexPreview,
  isExpectedOccupantForGroup,
  effectiveSyncGroupId,
  isGroupVisible,
  rangeFor,
} from '../../utils/forms/LiveGroupFilterUtils.js';

const EMPTY_OVERLAPS = Object.freeze([]);
const EMPTY_CONFLICTS = Object.freeze({});

const NUMBERING_MODE_OPTIONS = [
  { value: 'fixed', label: 'Fixed' },
  { value: 'provider', label: 'Provider' },
  { value: 'next_available', label: 'Next Avail' },
];

const LiveGroupCard = memo(function LiveGroupCard({
  group,
  hasChannelConflict,
  overlaps,
  onToggle,
  onToggleAutoSync,
  onNumberingModeChange,
  onConfigure,
  onApplyGroupChange,
}) {
  const numberingMode =
    group.custom_properties?.channel_numbering_mode || 'fixed';
  const showAutoSyncControls = group.auto_channel_sync && group.enabled;

  return (
    <Stack
      gap={4}
      data-testid="group-card"
      style={{
        padding: '8px',
        border: '1px solid #444',
        borderRadius: '8px',
        backgroundColor: group.enabled ? '#2A2A2E' : '#1E1E22',
      }}
    >
      <Tooltip
        label={
          group.enabled && group.is_stale
            ? 'This group was not seen in the last M3U refresh and will be deleted after the retention period expires'
            : ''
        }
        disabled={!group.enabled || !group.is_stale}
        multiline
        w={220}
      >
        <Button
          color={
            group.enabled ? (group.is_stale ? 'orange' : 'green') : 'gray'
          }
          variant="filled"
          onClick={() => onToggle(group.channel_group)}
          radius="md"
          size="xs"
          leftSection={
            group.enabled ? <CircleCheck size={14} /> : <CircleX size={14} />
          }
          fullWidth
        >
          <Text size="xs" truncate>
            {group.name}
          </Text>
        </Button>
      </Tooltip>

      <Stack gap={4}>
        <Flex align="center" gap="xs" justify="space-between">
          <Checkbox
            label="Auto Channel Sync"
            checked={group.auto_channel_sync && group.enabled}
            disabled={!group.enabled}
            onChange={() => onToggleAutoSync(group.channel_group)}
            size="xs"
          />
          {showAutoSyncControls && (
            <Tooltip
              label="Configure advanced options for this group"
              withArrow
            >
              <ActionIcon
                variant="subtle"
                size="sm"
                onClick={() => onConfigure(group)}
                aria-label="Configure group"
              >
                <Cog size={14} />
              </ActionIcon>
            </Tooltip>
          )}
        </Flex>

        {showAutoSyncControls && (
          <>
            <Tooltip
              label={
                <div>
                  <div>
                    <strong>Fixed:</strong> Start at a specific number and
                    increment
                  </div>
                  <div>
                    <strong>Provider:</strong> Use channel numbers from the M3U
                    source
                  </div>
                  <div>
                    <strong>Next Available:</strong> Auto-assign starting from
                    1, skipping used numbers
                  </div>
                </div>
              }
              withArrow
              multiline
              w={280}
              openDelay={500}
            >
              <Box>
                <Text size="xs" mb={6}>
                  Channel Numbering Mode
                </Text>
                <SegmentedControl
                  value={numberingMode}
                  onChange={(value) =>
                    onNumberingModeChange(group.channel_group, value)
                  }
                  data={NUMBERING_MODE_OPTIONS}
                  size="xs"
                  fullWidth
                />
              </Box>
            </Tooltip>

            {numberingMode !== 'next_available' && (
              <Text size="xs" c="dimmed" mt={-2}>
                {numberingMode === 'provider'
                  ? 'Provider numbers; falls back to Start - End.'
                  : 'Channels number sequentially from Start - End.'}
              </Text>
            )}

            <AutoSyncBasic
              group={group}
              overlaps={overlaps}
              groupConflicts={
                hasChannelConflict
                  ? {
                      [group.channel_group]: {
                        hasChannelConflict: true,
                      },
                    }
                  : EMPTY_CONFLICTS
              }
              onApplyGroupChange={onApplyGroupChange}
            />
          </>
        )}
      </Stack>
    </Stack>
  );
});

const LiveGroupFilter = ({
  playlist,
  groupStates,
  setGroupStates,
  autoEnableNewGroupsLive,
  setAutoEnableNewGroupsLive,
}) => {
  const channelGroups = useChannelsStore((s) => s.channelGroups);
  const streamProfiles = useStreamProfilesStore((s) => s.profiles);
  const fetchStreamProfiles = useStreamProfilesStore((s) => s.fetchProfiles);
  const [groupFilter, setGroupFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const [epgSources, setEpgSources] = useState([]);

  const {
    logos: channelLogos,
    ensureLogosLoaded,
    isLoading: logosLoading,
  } = useChannelLogoSelection();
  const [logoModalOpen, setLogoModalOpen] = useState(false);
  const [currentEditingGroupId, setCurrentEditingGroupId] = useState(null);
  const [configuringGroupId, setConfiguringGroupId] = useState(null);

  const configureSnapshotRef = useRef(null);

  const [groupConflicts, setGroupConflicts] = useState({});
  const conflictTimersRef = useRef({});

  const conflictAbortRef = useRef({});

  const conflictSourcesRef = useRef({});

  const lastConflictSigRef = useRef({});

  const [regexPreviewState, setRegexPreviewState] = useState({});
  const regexPreviewTimersRef = useRef({});
  const regexPreviewCacheRef = useRef({});

  const regexPreviewAbortRef = useRef({});
  const configuringGroup = configuringGroupId
    ? groupStates.find((g) => g.channel_group === configuringGroupId)
    : null;
  const applyGroupChange = useCallback(
    (nextGroupState) => {
      setGroupStates((prev) =>
        prev.map((state) =>
          state.channel_group === nextGroupState.channel_group
            ? nextGroupState
            : state
        )
      );
    },
    [setGroupStates]
  );

  const setConflictSource = (groupId, source, value) => {
    const prev = conflictSourcesRef.current[groupId] || {
      occupant: false,
      form: false,
    };
    if (prev[source] === value) return;
    const next = { ...prev, [source]: value };
    conflictSourcesRef.current[groupId] = next;
    setGroupConflicts((prevState) => ({
      ...prevState,
      [groupId]: { hasChannelConflict: next.occupant || next.form },
    }));
  };

  const scheduleConflictScan = (
    groupId,
    rawStart,
    rawEnd,
    expectedGroupId = groupId
  ) => {
    if (conflictTimersRef.current[groupId]) {
      clearTimeout(conflictTimersRef.current[groupId]);
    }
    if (conflictAbortRef.current[groupId]) {
      conflictAbortRef.current[groupId].abort();
    }
    const start = Number(rawStart);
    const end =
      rawEnd === null || rawEnd === undefined || rawEnd === ''
        ? start
        : Number(rawEnd);
    if (!Number.isFinite(start) || start <= 0) {
      setConflictSource(groupId, 'occupant', false);
      return;
    }
    conflictTimersRef.current[groupId] = setTimeout(async () => {
      const controller = new AbortController();
      conflictAbortRef.current[groupId] = controller;
      try {
        const result = await getChannelsInRange(start, end, controller);
        const occupants = Array.isArray(result?.occupants)
          ? result.occupants
          : [];
        const unexpected = occupants.filter(
          (o) => !isExpectedOccupantForGroup(o, expectedGroupId, playlist)
        );
        setConflictSource(groupId, 'occupant', unexpected.length > 0);
      } catch (e) {

        if (e?.name === 'AbortError') return;
        throw e;
      }
    }, 300);
  };

  useEffect(() => {

    return () => {
      abortTimers(conflictTimersRef, conflictAbortRef);
    };
  }, []);

  useEffect(() => {
    const ranges = new Map();
    for (const g of groupStates) {
      const r = rangeFor(g);
      if (r) ranges.set(g.channel_group, r);
    }

    for (const g of groupStates) {
      const range = ranges.get(g.channel_group);
      if (!range) {

        if (conflictTimersRef.current[g.channel_group]) {
          clearTimeout(conflictTimersRef.current[g.channel_group]);
          delete conflictTimersRef.current[g.channel_group];
        }
        if (conflictAbortRef.current[g.channel_group]) {
          conflictAbortRef.current[g.channel_group].abort();
          delete conflictAbortRef.current[g.channel_group];
        }
        setConflictSource(g.channel_group, 'form', false);
        setConflictSource(g.channel_group, 'occupant', false);
        delete lastConflictSigRef.current[g.channel_group];
        continue;
      }

      let hasFormConflict = false;
      for (const [otherId, otherRange] of ranges) {
        if (otherId === g.channel_group) continue;
        if (range.start <= otherRange.end && otherRange.start <= range.end) {
          hasFormConflict = true;
          break;
        }
      }
      setConflictSource(g.channel_group, 'form', hasFormConflict);

      const sig = `${range.start}|${range.end}`;
      if (lastConflictSigRef.current[g.channel_group] !== sig) {
        lastConflictSigRef.current[g.channel_group] = sig;
        scheduleConflictScan(
          g.channel_group,
          range.startRaw,
          g.auto_sync_channel_end,
          effectiveSyncGroupId(g)
        );
      }
    }

  }, [groupStates]);

  const scheduleRegexPreview = (group, opts) => {
    const groupId = group.channel_group;
    const find = opts.find || '';
    const replace = opts.replace ?? '';
    const match = opts.match || '';
    const exclude = opts.exclude || '';
    const emptyState = {
      findResult: null,
      filterResult: null,
      excludeResult: null,
      loading: false,
    };

    const cancelPending = () => {
      if (regexPreviewTimersRef.current[groupId]) {
        clearTimeout(regexPreviewTimersRef.current[groupId]);
        regexPreviewTimersRef.current[groupId] = null;
      }
      if (regexPreviewAbortRef.current[groupId]) {
        regexPreviewAbortRef.current[groupId].abort();
        regexPreviewAbortRef.current[groupId] = null;
      }
    };
    if (!find && !match && !exclude) {
      cancelPending();
      setRegexPreviewState((prev) => ({ ...prev, [groupId]: emptyState }));
      return;
    }

    const accountId = playlist?.id ?? '';
    const cacheKey = `${accountId}|${groupId}|${find}|${replace}|${match}|${exclude}`;
    const cached = regexPreviewCacheRef.current[cacheKey];
    if (cached) {
      cancelPending();
      setRegexPreviewState((prev) => ({
        ...prev,
        [groupId]: { ...cached, loading: false },
      }));
      return;
    }
    if (regexPreviewTimersRef.current[groupId]) {
      clearTimeout(regexPreviewTimersRef.current[groupId]);
    }
    if (regexPreviewAbortRef.current[groupId]) {
      regexPreviewAbortRef.current[groupId].abort();
    }
    setRegexPreviewState((prev) => ({
      ...prev,
      [groupId]: {
        ...(prev[groupId] || {
          findResult: null,
          filterResult: null,
          excludeResult: null,
        }),
        loading: true,
      },
    }));
    regexPreviewTimersRef.current[groupId] = setTimeout(async () => {
      const controller = new AbortController();
      regexPreviewAbortRef.current[groupId] = controller;
      let response;
      try {
        response = await getStreamsRegexPreview(
          group,
          find,
          replace,
          match,
          exclude,
          controller,
          playlist
        );
      } catch (e) {
        if (e?.name === 'AbortError') return;
        throw e;
      }
      if (!response) {
        setRegexPreviewState((prev) => ({ ...prev, [groupId]: emptyState }));
        return;
      }
      const buildResult = (key, errorKey) => ({
        matches: response[`${key}_matches`] || [],
        match_count: response[`${key}_match_count`] || 0,
        total_in_group: response.total_in_group || 0,
        total_scanned: response.total_scanned || 0,
        scan_limit_hit: !!response.scan_limit_hit,
        error: response[errorKey] || null,
      });
      const next = {
        findResult: find ? buildResult('find', 'find_error') : null,
        filterResult: match ? buildResult('filter', 'match_error') : null,
        excludeResult: exclude ? buildResult('exclude', 'exclude_error') : null,
        loading: false,
      };
      regexPreviewCacheRef.current[cacheKey] = next;
      setRegexPreviewState((prev) => ({
        ...prev,
        [groupId]: next,
      }));
    }, 500);
  };

  useEffect(() => {
    return () => {
      abortTimers(regexPreviewTimersRef, regexPreviewAbortRef);
    };
  }, []);

  useEffect(() => {
    if (!configuringGroup) return;
    const cp = configuringGroup.custom_properties || {};
    scheduleRegexPreview(
      configuringGroup,
      getRegexOptions(
        cp.name_regex_pattern || '',
        cp.name_replace_pattern ?? '',
        cp.name_match_regex || '',
        cp.name_match_exclude_regex || ''
      )
    );

  }, [configuringGroup?.channel_group]);

  useEffect(() => {
    ensureLogosLoaded();
  }, [ensureLogosLoaded]);

  useEffect(() => {
    if (streamProfiles.length === 0) {
      fetchStreamProfiles();
    }
  }, [streamProfiles.length, fetchStreamProfiles]);

  useEffect(() => {
    const fetchEPGSources = async () => {
      try {
        const sources = await getEPGs();
        setEpgSources(sources || []);
      } catch (error) {
        console.error('Failed to fetch EPG sources:', error);
      }
    };
    fetchEPGSources();
  }, []);

  const lastInitKey = useRef(null);
  useEffect(() => {
    if (Object.keys(channelGroups).length === 0) {
      return;
    }
    const groupIds = (playlist.channel_groups || [])
      .map((g) => g.channel_group)
      .sort()
      .join(',');
    const initKey = `${playlist.id}:${groupIds}`;
    if (lastInitKey.current === initKey) {
      return;
    }
    lastInitKey.current = initKey;

    setGroupStates(
      playlist.channel_groups
        .filter((group) => channelGroups[group.channel_group])
        .map((group) => {
          let customProps = {};
          if (group.custom_properties) {
            try {
              customProps =
                typeof group.custom_properties === 'string'
                  ? JSON.parse(group.custom_properties)
                  : group.custom_properties;
            } catch {
              customProps = {};
            }
          }
          return {
            ...group,
            name: channelGroups[group.channel_group].name,
            auto_channel_sync: group.auto_channel_sync || false,
            auto_sync_channel_start: group.auto_sync_channel_start || 1.0,
            auto_sync_channel_end: group.auto_sync_channel_end ?? null,
            custom_properties: customProps,
            original_enabled: group.enabled,
          };
        })
    );
  }, [playlist, channelGroups]);

  const toggleGroupEnabled = useCallback(
    (id) => {
      setGroupStates((prev) =>
        prev.map((state) =>
          state.channel_group == id
            ? { ...state, enabled: !state.enabled }
            : state
        )
      );
    },
    [setGroupStates]
  );

  const toggleAutoSync = useCallback(
    (id) => {
      setGroupStates((prev) =>
        prev.map((state) => {
          if (state.channel_group != id) return state;
          const turningOn = !state.auto_channel_sync;
          const next = { ...state, auto_channel_sync: turningOn };
          if (!turningOn) return next;

          const currentStart = state.auto_sync_channel_start;
          if (currentStart && currentStart > 1) return next;

          next.auto_sync_channel_start = computeAutoSyncStart(prev, id);
          return next;
        })
      );
    },
    [setGroupStates]
  );

  const updateNumberingMode = useCallback(
    (id, value) => {
      setGroupStates((prev) =>
        prev.map((state) => {
          if (state.channel_group !== id) return state;
          return {
            ...state,
            custom_properties: {
              ...state.custom_properties,
              channel_numbering_mode: value || 'fixed',
            },
          };
        })
      );
    },
    [setGroupStates]
  );

  const openConfigure = useCallback((group) => {

    configureSnapshotRef.current = {
      ...group,
      custom_properties: {
        ...(group.custom_properties || {}),
      },
    };
    setConfiguringGroupId(group.channel_group);
  }, []);

  const handleLogoSuccess = ({ logo }) => {
    if (logo && logo.id && currentEditingGroupId !== null) {
      setGroupStates((prev) =>
        prev.map((state) => {
          if (state.channel_group === currentEditingGroupId) {
            return {
              ...state,
              custom_properties: {
                ...state.custom_properties,
                custom_logo_id: logo.id,
              },
            };
          }
          return state;
        })
      );
      ensureLogosLoaded();
    }
    setLogoModalOpen(false);
    setCurrentEditingGroupId(null);
  };

  const selectAll = useCallback(() => {
    setGroupStates((prev) =>
      prev.map((state) => {
        if (
          !isGroupVisible(state, groupFilter, statusFilter) ||
          state.enabled
        ) {
          return state;
        }
        return { ...state, enabled: true };
      })
    );
  }, [groupFilter, setGroupStates, statusFilter]);

  const deselectAll = useCallback(() => {
    setGroupStates((prev) =>
      prev.map((state) => {
        if (
          !isGroupVisible(state, groupFilter, statusFilter) ||
          !state.enabled
        ) {
          return state;
        }
        return { ...state, enabled: false };
      })
    );
  }, [groupFilter, setGroupStates, statusFilter]);

  const overlapsByGroup = useMemo(() => {
    const map = new Map();
    for (const group of groupStates) {
      if (!group.enabled || !group.auto_channel_sync) continue;
      const overlaps = computeRangeOverlapsFor(group, groupStates);
      if (overlaps.length > 0) {
        map.set(group.channel_group, overlaps);
      }
    }
    return map;
  }, [groupStates]);

  const visibleGroups = groupStates
    .filter((group) => isGroupVisible(group, groupFilter, statusFilter))
    .sort((a, b) => a.name.localeCompare(b.name));

  return (
    <Stack style={{ paddingTop: 10 }}>
      <Alert icon={<Info size={16} />} color="blue" variant="light">
        <Text size="sm">
          <strong>Auto Channel Sync:</strong> When enabled, channels will be
          automatically created for all streams in the group during M3U updates,
          and removed when streams are no longer present. Set a starting channel
          number for each group to organize your channels.
        </Text>
      </Alert>

      <Checkbox
        label="Automatically enable new groups discovered on future scans"
        checked={autoEnableNewGroupsLive}
        onChange={(event) =>
          setAutoEnableNewGroupsLive(event.currentTarget.checked)
        }
        size="sm"
        description="When disabled, new groups from the M3U source will be created but disabled by default. You can enable them manually later."
      />

      <OrphanCleanupControl playlist={playlist} />

      <Flex gap="sm" align="center">
        <TextInput
          placeholder="Filter groups..."
          value={groupFilter}
          onChange={(event) => setGroupFilter(event.currentTarget.value)}
          style={{ flex: 1 }}
          size="xs"
        />
        <SegmentedControl
          value={statusFilter}
          onChange={setStatusFilter}
          size="xs"
          data={[
            { label: 'All', value: 'all' },
            { label: 'Enabled', value: 'enabled' },
            { label: 'Disabled', value: 'disabled' },
          ]}
        />
        <Button variant="default" size="xs" onClick={selectAll}>
          Select Visible
        </Button>
        <Button variant="default" size="xs" onClick={deselectAll}>
          Deselect Visible
        </Button>
      </Flex>

      <Divider label="Groups & Auto Sync Settings" labelPosition="center" />

      <Box style={{ maxHeight: 'calc(50vh - 80px)', overflowY: 'auto' }}>
        <SimpleGrid
          cols={{ base: 1, sm: 2, md: 3 }}
          spacing="xs"
          verticalSpacing="xs"
        >
          {visibleGroups.map((group) => (
            <LiveGroupCard
              key={group.channel_group}
              group={group}
              hasChannelConflict={
                !!groupConflicts[group.channel_group]?.hasChannelConflict
              }
              overlaps={
                overlapsByGroup.get(group.channel_group) || EMPTY_OVERLAPS
              }
              onToggle={toggleGroupEnabled}
              onToggleAutoSync={toggleAutoSync}
              onNumberingModeChange={updateNumberingMode}
              onConfigure={openConfigure}
              onApplyGroupChange={applyGroupChange}
            />
          ))}
        </SimpleGrid>
      </Box>

      {}
      <GroupConfigureModal
        opened={!!configuringGroup}
        onDone={() => {
          configureSnapshotRef.current = null;
          setConfiguringGroupId(null);
        }}
        onCancel={() => {

          if (configureSnapshotRef.current) {
            applyGroupChange(configureSnapshotRef.current);
          }
          configureSnapshotRef.current = null;
          setConfiguringGroupId(null);
        }}
        group={configuringGroup}
      >
        {configuringGroup && (
          <ErrorBoundary inline>
            <Suspense fallback={<Loader />}>
              <AutoSyncAdvanced
                group={configuringGroup}
                epgSources={epgSources}
                channelGroups={channelGroups}
                streamProfiles={streamProfiles}
                regexPreviewState={regexPreviewState}
                onApplyGroupChange={applyGroupChange}
                onScheduleRegexPreview={scheduleRegexPreview}
                onOpenLogoUpload={(groupId) => {
                  setCurrentEditingGroupId(groupId);
                  setLogoModalOpen(true);
                }}
                channelLogos={channelLogos}
                playlist={playlist}
                logosLoading={logosLoading}
                ensureLogosLoaded={ensureLogosLoaded}
              />
            </Suspense>
          </ErrorBoundary>
        )}
      </GroupConfigureModal>

      {}
      {logoModalOpen && (
        <ErrorBoundary inline>
          <Suspense fallback={<Loader />}>
            <LogoForm
              isOpen={logoModalOpen}
              onClose={() => {
                setLogoModalOpen(false);
                setCurrentEditingGroupId(null);
              }}
              onSuccess={handleLogoSuccess}
            />
          </Suspense>
        </ErrorBoundary>
      )}
    </Stack>
  );
};

export default LiveGroupFilter;
