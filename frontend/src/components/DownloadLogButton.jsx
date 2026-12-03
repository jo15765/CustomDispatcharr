import React, { useState } from 'react';
import { Button } from '@mantine/core';
import API from '../api';

const DownloadLogButton = ({ name, ...props }) => {
  const [busy, setBusy] = useState(false);
  return (
    <Button
      size="xs"
      variant="subtle"
      loading={busy}
      onClick={async () => {
        setBusy(true);
        try {
          await API.downloadLogFile(name);
        } catch {

        } finally {
          setBusy(false);
        }
      }}
      {...props}
    >
      Download
    </Button>
  );
};

export default DownloadLogButton;
