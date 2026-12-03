
import React from 'react';
import { Button, Modal, Stack, Group, Text } from '@mantine/core';

const GroupConfigureModal = ({ opened, onDone, onCancel, group, children }) => {
  if (!group) return null;
  const streamCount =
    typeof group.stream_count === 'number' ? group.stream_count : null;

  return (
    <Modal
      opened={opened}
      onClose={onCancel}
      withCloseButton={false}
      size="lg"
      title={
        <Group gap="xs">
          <Text fw={600}>Configure: {group.name}</Text>
          {streamCount !== null && (
            <Text size="xs" c="dimmed">
              ({streamCount} stream{streamCount === 1 ? '' : 's'} available)
            </Text>
          )}
        </Group>
      }
      styles={{ content: { '--mantine-color-body': '#27272A' } }}
    >
      <Stack gap="md">{children}</Stack>
      {}
      <Group justify="flex-end" gap="xs" mt="md">
        <Button variant="default" onClick={onCancel} size="xs">
          Cancel
        </Button>
        <Button variant="filled" color="blue" onClick={onDone} size="xs">
          Done
        </Button>
      </Group>
    </Modal>
  );
};

export default GroupConfigureModal;
