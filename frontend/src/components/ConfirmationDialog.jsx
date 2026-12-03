import { Modal, Group, Button, Checkbox, Box } from '@mantine/core';
import React, { useEffect, useState } from 'react';
import useWarningsStore from '../store/warnings';

const ConfirmationDialog = ({
  opened,
  onClose,
  onConfirm,
  title = 'Confirm Action',
  message = 'Are you sure you want to proceed?',
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  actionKey,
  onSuppressChange,
  size = 'md',
  zIndex = 1000,
  showDeleteFileOption = false,
  deleteFileLabel = 'Also delete files from disk',
  showStopStreamOption = false,
  stopStreamLabel = 'Also stop active channel if playing',
  loading = false,
  confirmColor = 'red',
}) => {
  const suppressWarning = useWarningsStore((s) => s.suppressWarning);
  const isWarningSuppressed = useWarningsStore((s) => s.isWarningSuppressed);
  const setActionPreference = useWarningsStore((s) => s.setActionPreference);
  const getActionPreference = useWarningsStore((s) => s.getActionPreference);
  const [suppressChecked, setSuppressChecked] = useState(
    isWarningSuppressed(actionKey)
  );
  const [deleteFiles, setDeleteFiles] = useState(false);
  const [stopStream, setStopStream] = useState(false);

  useEffect(() => {
    if (!opened) {
      return;
    }
    setSuppressChecked(isWarningSuppressed(actionKey));
    setDeleteFiles(false);
    if (showStopStreamOption && actionKey) {
      setStopStream(getActionPreference(actionKey, 'stopStream', false));
    } else {
      setStopStream(false);
    }
  }, [
    opened,
    actionKey,
    showStopStreamOption,
    isWarningSuppressed,
    getActionPreference,
  ]);

  const handleToggleSuppress = (e) => {
    setSuppressChecked(e.currentTarget.checked);
    if (onSuppressChange) {
      onSuppressChange(e.currentTarget.checked);
    }
  };

  const handleConfirm = () => {
    if (showStopStreamOption && actionKey) {
      setActionPreference(actionKey, { stopStream });
    }
    if (suppressChecked) {
      suppressWarning(actionKey);
    }
    if (showStopStreamOption) {
      onConfirm(stopStream);
    } else if (showDeleteFileOption) {
      onConfirm(deleteFiles);
    } else {
      onConfirm();
    }
    setDeleteFiles(false);
  };

  const handleClose = () => {
    setDeleteFiles(false);
    setStopStream(false);
    onClose();
  };

  return (
    <Modal
      opened={opened}
      onClose={handleClose}
      title={title}
      size={size}
      centered
      zIndex={zIndex}
    >
      <Box mb={20}>{message}</Box>

      {showDeleteFileOption && (
        <Checkbox
          checked={deleteFiles}
          onChange={(event) => setDeleteFiles(event.currentTarget.checked)}
          label={deleteFileLabel}
          mb="md"
        />
      )}

      {showStopStreamOption && (
        <Checkbox
          checked={stopStream}
          onChange={(event) => setStopStream(event.currentTarget.checked)}
          label={stopStreamLabel}
          mb="md"
        />
      )}

      {actionKey && (
        <Checkbox
          label="Don't ask me again"
          checked={suppressChecked}
          onChange={handleToggleSuppress}
          mb={20}
        />
      )}

      <Group justify="flex-end">
        <Button variant="outline" onClick={handleClose} disabled={loading}>
          {cancelLabel}
        </Button>
        <Button
          color={confirmColor}
          onClick={handleConfirm}
          loading={loading}
          disabled={loading}
          loaderProps={{ type: 'dots' }}
        >
          {confirmLabel}
        </Button>
      </Group>
    </Modal>
  );
};

export default ConfirmationDialog;
