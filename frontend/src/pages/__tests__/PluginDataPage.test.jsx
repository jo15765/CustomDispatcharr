import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { MantineProvider } from '@mantine/core';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import PluginDataPage from '../PluginDataPage';
import { usePluginStore } from '../../store/plugins';
import { runPluginAction, updatePluginSettings } from '../../utils/pages/PluginsUtils';

const manifest = JSON.parse(
  readFileSync(
    resolve(dirname(fileURLToPath(import.meta.url)), '../../../../bundled_plugins/viewer_log/plugin.json'),
    'utf8'
  )
);

const viewerLog = {
  key: 'viewer_log',
  name: 'Viewer Log',
  enabled: true,
  settings: {},
  fields: manifest.fields,
  actions: manifest.actions,
  page: manifest.page,
  capabilities: [],
  acknowledged_capabilities: [],
};

vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    useParams: () => ({ key: 'viewer_log' }),
  };
});

vi.mock('../../store/plugins', () => ({
  usePluginStore: Object.assign(vi.fn(), { getState: vi.fn() }),
  needsCapabilityAck: () => false,
}));

vi.mock('../../utils/pages/PluginsUtils', () => ({
  runPluginAction: vi.fn(async () => ({ success: true, result: { rows: [] } })),
  setPluginEnabled: vi.fn(),
  updatePluginSettings: vi.fn(async () => true),
}));

vi.mock('../../utils/notificationUtils', () => ({
  showNotification: vi.fn(),
}));

const updatePlugin = vi.fn();

const renderPage = () => render(
  <MantineProvider env="test">
    <PluginDataPage />
  </MantineProvider>
);

describe('Viewer Log storage settings', () => {
  beforeEach(() => {
    updatePlugin.mockReset();
    runPluginAction.mockClear();
    updatePluginSettings.mockClear();
    updatePluginSettings.mockResolvedValue(true);
    usePluginStore.mockImplementation((selector) => selector({ plugins: [viewerLog] }));
    usePluginStore.getState.mockReturnValue({
      updatePlugin,
      requestEnableConfirmation: vi.fn(),
    });
  });

  it('saves external PostgreSQL connection settings from the Storage tab', async () => {
    renderPage();
    expect(await screen.findByText('Nothing recorded yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Storage' }));

    expect(screen.getByRole('combobox', { name: 'Storage' })).toHaveValue('Built-in SQLite (no setup)');
    expect(screen.queryByRole('textbox', { name: 'Host' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Test' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Record a viewing' })).not.toBeInTheDocument();

    Element.prototype.scrollIntoView = () => {};
    const user = userEvent.setup();
    await user.click(screen.getByRole('combobox', { name: 'Storage' }));
    await user.click(await screen.findByRole('option', { name: 'External PostgreSQL' }));

    expect(await screen.findByRole('textbox', { name: 'Host' })).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: 'Host' }), { target: { value: 'db.example' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'Database' }), { target: { value: 'viewer_cloud' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'User' }), { target: { value: 'viewer' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      expect(updatePluginSettings).toHaveBeenCalledWith(
        'viewer_log',
        expect.objectContaining({
          storage: 'postgres',
          pg_host: 'db.example',
          pg_database: 'viewer_cloud',
          pg_user: 'viewer',
          pg_password: 'secret',
        })
      );
    });
    expect(updatePlugin).toHaveBeenCalledWith('viewer_log', {
      settings: expect.objectContaining({ storage: 'postgres', pg_host: 'db.example' }),
    });
  });

  it('keeps the SQLite retention fields when built-in storage stays selected', async () => {
    renderPage();
    expect(await screen.findByText('Nothing recorded yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Storage' }));
    expect(screen.getByRole('textbox', { name: 'SQLite viewing sessions (days)' })).toHaveValue('14');
    expect(screen.queryByRole('textbox', { name: 'Host' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => {
      expect(updatePluginSettings).toHaveBeenCalledWith('viewer_log', {});
    });
  });
});
