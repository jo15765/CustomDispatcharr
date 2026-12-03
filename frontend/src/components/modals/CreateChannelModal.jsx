import React from 'react';
import {
  Modal,
  Stack,
  Text,
  Radio,
  RadioGroup,
  NumberInput,
  Checkbox,
  Group,
  Button,
  MultiSelect,
  Divider,
} from '@mantine/core';

const CreateChannelModal = ({
  opened,
  onClose,
  mode,
  onModeChange,
  numberValue,
  onNumberValueChange,
  rememberChoice,
  onRememberChoiceChange,
  onConfirm,

  isBulk = false,
  streamCount = 1,
  streamName = '',

  selectedProfileIds,
  onProfileIdsChange,
  channelProfiles = [],
}) => {
  const title = isBulk ? 'Create Channels Options' : 'Create Channel';
  const confirmLabel = isBulk ? 'Create Channels' : 'Create Channel';
  const numberingLabel = isBulk ? 'Numbering Mode' : 'Number Assignment';

  const customModeValue = isBulk ? 'custom' : 'specific';

  const profileOptions = [
    {
      group: 'Special',
      items: [
        { value: 'all', label: 'All Profiles' },
        { value: 'none', label: 'No Profiles' },
      ],
    },
    {
      group: 'Profiles',
      items: channelProfiles
        .filter((profile) => profile.id.toString() !== '0')
        .map((profile) => ({
          value: profile.id.toString(),
          label: profile.name,
        })),
    },
  ];

  const handleProfileChange = (newValue) => {
    const lastSelected = newValue[newValue.length - 1];

    if (lastSelected === 'all' || lastSelected === 'none') {
      onProfileIdsChange([lastSelected]);
    }

    else if (newValue.includes('all') || newValue.includes('none')) {
      onProfileIdsChange(newValue.filter((v) => v !== 'all' && v !== 'none'));
    }

    else {
      onProfileIdsChange(newValue);
    }
  };

  return (
    <Modal opened={opened} onClose={onClose} title={title} size="md" centered>
      <Stack spacing="md">
        <Text size="sm" c="dimmed">
          {isBulk
            ? `Configure options for creating ${streamCount} channels from selected streams:`
            : `Configure options for creating a channel from "${streamName}":`}
        </Text>

        <Divider label="Channel Profiles" labelPosition="left" />

        <MultiSelect
          label="Channel Profiles"
          description="Select 'All Profiles' to add to all profiles, 'No Profiles' to not add to any profile, or choose specific profiles"
          placeholder="Select profiles..."
          data={profileOptions}
          value={selectedProfileIds}
          onChange={handleProfileChange}
          searchable
          clearable
        />

        <Divider label="Channel Number" labelPosition="left" />

        <RadioGroup value={mode} onChange={onModeChange} label={numberingLabel}>
          <Stack mt="xs" spacing="xs">
            <Radio
              value="provider"
              label={isBulk ? 'Use Provider Numbers' : 'Use Provider Number'}
              description={
                isBulk
                  ? 'Use tvg-chno or channel-number from stream metadata, auto-assign for conflicts'
                  : 'Use tvg-chno or channel-number from stream metadata, auto-assign if not available'
              }
            />
            <Radio
              value="auto"
              label={
                isBulk ? 'Auto-Assign Sequential' : 'Auto-Assign Next Available'
              }
              description={
                isBulk
                  ? 'Start from the lowest available channel number and increment by 1'
                  : 'Automatically assign the next available channel number'
              }
            />
            <Radio
              value="highest"
              label="Auto-Assign After Highest"
              description={
                isBulk
                  ? 'Assign numbers sequentially starting after the current highest channel'
                  : 'Assign the number immediately after the current highest channel'
              }
            />
            <Radio
              value={customModeValue}
              label={
                isBulk ? 'Start from Custom Number' : 'Use Specific Number'
              }
              description={
                isBulk
                  ? 'Start sequential numbering from a specific channel number'
                  : 'Use a specific channel number'
              }
            />
          </Stack>
        </RadioGroup>

        {mode === customModeValue && (
          <NumberInput
            label={isBulk ? 'Starting Channel Number' : 'Channel Number'}
            description={
              isBulk
                ? 'Channel numbers will be assigned starting from this number'
                : 'The specific channel number to assign'
            }
            value={numberValue}
            onChange={onNumberValueChange}
            min={1}
            placeholder={
              isBulk ? 'Enter starting number...' : 'Enter channel number...'
            }
          />
        )}

        <Checkbox
          checked={rememberChoice}
          onChange={(event) =>
            onRememberChoiceChange(event.currentTarget.checked)
          }
          label="Remember this choice and don't ask again"
        />

        <Group justify="flex-end" mt="md">
          <Button variant="default" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={onConfirm}>{confirmLabel}</Button>
        </Group>
      </Stack>
    </Modal>
  );
};

export default CreateChannelModal;
