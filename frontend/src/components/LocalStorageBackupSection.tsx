/** Settings accordion for IndexedDB persistence health, .json/.chessvault file backup, and browser-only PKCE cloud sync. */
import { useCallback, useEffect, useState } from 'react';
import {
  Cloud,
  Download,
  HardDrive,
  Loader2,
  Lock,
  Upload,
} from 'lucide-react';
import {
  importBackupFromText,
  pickBackupFile,
  saveBackupFile,
} from '../db/backup';
import {
  disconnectCloudProvider,
  getCloudStatus,
  getEnvClientId,
  restoreBackupFromCloud,
  startCloudOAuthPkce,
  uploadBackupToCloud,
  type CloudConnectionStatus,
  type CloudProviderId,
} from '../db/cloudSync';
import {
  formatBytes,
  getStorageHealth,
  requestPersistentStorageOnFirstImport,
  type StorageHealthReport,
} from '../db/storageHealth';

interface LocalStorageBackupSectionProps {
  isSignedIn?: boolean;
  onHistoryImported?: () => void;
}

export function LocalStorageBackupSection({
  isSignedIn = false,
  onHistoryImported,
}: LocalStorageBackupSectionProps) {
  const [health, setHealth] = useState<StorageHealthReport | null>(null);
  const [passphrase, setPassphrase] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [dropboxStatus, setDropboxStatus] = useState<CloudConnectionStatus | null>(null);
  const [gdriveStatus, setGdriveStatus] = useState<CloudConnectionStatus | null>(null);
  const [dropboxClientId, setDropboxClientId] = useState(() => getEnvClientId('dropbox'));
  const [gdriveClientId, setGdriveClientId] = useState(() => getEnvClientId('gdrive'));

  const refresh = useCallback(async () => {
    const [h, dbx, gd] = await Promise.all([
      getStorageHealth(),
      getCloudStatus('dropbox'),
      getCloudStatus('gdrive'),
    ]);
    setHealth(h);
    setDropboxStatus(dbx);
    setGdriveStatus(gd);
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleRequestPersist = async () => {
    setBusy('persist');
    setError(null);
    setMessage(null);
    try {
      const granted = await requestPersistentStorageOnFirstImport();
      await refresh();
      setMessage(
        granted
          ? 'Persistent browser storage granted.'
          : 'Browser kept best-effort storage (grant may require bookmarking or installing as an app).',
      );
    } finally {
      setBusy(null);
    }
  };

  const handleExport = async () => {
    setBusy('export');
    setError(null);
    setMessage(null);
    try {
      const result = await saveBackupFile(passphrase || undefined, { isSignedIn });
      setMessage(
        `Exported ${result.gameCount} games to ${result.filename}${result.encrypted ? ' (AES-256-GCM encrypted)' : ''}.`,
      );
    } catch (err) {
      // Cancelling the native save picker raises AbortError and is not a failure.
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setError(err instanceof Error ? err.message : 'Export failed.');
    } finally {
      setBusy(null);
    }
  };

  const handleImport = async () => {
    setBusy('import');
    setError(null);
    setMessage(null);
    try {
      const file = await pickBackupFile();
      if (!file) return;
      const text = await file.text();
      const summary = await importBackupFromText(text, passphrase || undefined);
      await refresh();
      if (summary.importedAsCopy) {
        onHistoryImported?.();
      }
      setMessage(
        summary.importedAsCopy
          ? `Imported copy saved separately under Browser chess history: ${summary.gamesMerged} games, ${summary.analysesMerged} analyses, and ${summary.drillCardsMerged} puzzles.`
          : `Merged ${summary.gamesMerged} games, ${summary.analysesMerged} analyses, and ${summary.drillCardsMerged} drill cards.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Import failed.');
    } finally {
      setBusy(null);
    }
  };

  const handleCloudConnect = async (provider: CloudProviderId) => {
    setBusy(`connect-${provider}`);
    setError(null);
    setMessage(null);
    try {
      const cid = provider === 'dropbox' ? dropboxClientId : gdriveClientId;
      await startCloudOAuthPkce(provider, cid || undefined);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not start cloud OAuth.');
      setBusy(null);
    }
  };

  const handleCloudUpload = async (provider: CloudProviderId) => {
    setBusy(`upload-${provider}`);
    setError(null);
    setMessage(null);
    try {
      const res = await uploadBackupToCloud(provider, passphrase || undefined, { isSignedIn });
      await refresh();
      setMessage(
        `Backed up ${res.gameCount} games to ${provider === 'dropbox' ? 'Dropbox App Folder' : 'Google Drive App Data'}.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Cloud upload failed.');
    } finally {
      setBusy(null);
    }
  };

  const handleCloudRestore = async (provider: CloudProviderId) => {
    setBusy(`restore-${provider}`);
    setError(null);
    setMessage(null);
    try {
      const summary = await restoreBackupFromCloud(provider, passphrase || undefined);
      await refresh();
      if (summary.importedAsCopy) {
        onHistoryImported?.();
      }
      setMessage(
        summary.importedAsCopy
          ? `Restored copy saved separately under Browser chess history: ${summary.gamesMerged} games and ${summary.drillCardsMerged} puzzles.`
          : `Restored and merged ${summary.gamesMerged} games and ${summary.drillCardsMerged} drill cards.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Cloud restore failed.');
    } finally {
      setBusy(null);
    }
  };

  const handleCloudDisconnect = async (provider: CloudProviderId) => {
    await disconnectCloudProvider(provider);
    await refresh();
  };

  const renderCloudRow = (
    provider: CloudProviderId,
    label: string,
    scopeHint: string,
    status: CloudConnectionStatus | null,
    clientIdValue: string,
    onClientIdChange: (v: string) => void,
  ) => (
    <div className="space-y-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2.5">
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="text-xs font-semibold text-slate-900 dark:text-slate-100">
            {label}
          </div>
          <div className="text-[11px] text-slate-600 dark:text-slate-400">
            {scopeHint}
          </div>
        </div>
        <span
          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
            status?.connected
              ? 'bg-emerald-100 text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300'
              : 'bg-slate-200 text-slate-700 dark:bg-slate-700 dark:text-slate-300'
          }`}
        >
          {status?.connected ? 'Connected' : 'Not connected'}
        </span>
      </div>

      {!status?.connected ? (
        <div className="flex flex-wrap items-center gap-2">
          {!getEnvClientId(provider) && (
            <input
              type="text"
              value={clientIdValue}
              onChange={(e) => onClientIdChange(e.target.value)}
              placeholder={
                provider === 'dropbox' ? 'Dropbox App Key (PKCE)' : 'Google OAuth Client ID'
              }
              name={`${provider}ClientId`}
              aria-label={`${label} client ID`}
              className="min-w-0 flex-1 rounded-md border border-slate-500 bg-[var(--bg-elevated)] px-2.5 py-1 text-xs text-slate-900 placeholder:text-slate-500 dark:text-slate-100 dark:placeholder:text-slate-400"
            />
          )}
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void handleCloudConnect(provider)}
            className="inline-flex items-center gap-1 rounded-md bg-blue-700 px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-55 dark:bg-blue-600 dark:hover:bg-blue-500"
          >
            {busy === `connect-${provider}` && (
              <Loader2 className="h-3 w-3 animate-spin" />
            )}
            Connect PKCE
          </button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void handleCloudUpload(provider)}
            className="inline-flex items-center gap-1 rounded-md bg-blue-700 px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-55 dark:bg-blue-600 dark:hover:bg-blue-500"
          >
            {busy === `upload-${provider}` ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <Upload className="h-3 w-3" />
            )}
            Backup Now
          </button>
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void handleCloudRestore(provider)}
            className="inline-flex items-center gap-1 rounded-md border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-2.5 py-1 text-xs font-semibold text-slate-900 transition hover:bg-[var(--bg-hover)] disabled:opacity-55 dark:text-slate-100"
          >
            {busy === `restore-${provider}` ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <Download className="h-3 w-3" />
            )}
            Restore &amp; Merge
          </button>
          <button
            type="button"
            onClick={() => void handleCloudDisconnect(provider)}
            className="ml-auto text-[11px] font-medium text-slate-600 underline hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200"
          >
            Disconnect
          </button>
        </div>
      )}

      {status?.lastSyncedAt && (
        <div className="text-[10px] text-slate-600 dark:text-slate-400">
          Last synced: {new Date(status.lastSyncedAt).toLocaleString()}
        </div>
      )}
    </div>
  );

  return (
    <details
      className="mb-4 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3 text-xs"
      data-testid="local-storage-backup-section"
    >
      <summary className="flex cursor-pointer items-center gap-2 font-semibold text-slate-900 dark:text-slate-100">
        <HardDrive className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
        <span>Local Storage &amp; Cloud Backup</span>
      </summary>

      <div className="mt-3 space-y-3">
        {/* Storage Health */}
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2.5">
          <div className="flex items-center justify-between">
            <span className="font-medium text-slate-700 dark:text-slate-300">
              IndexedDB Usage
            </span>
            <span className="font-semibold tabular-nums text-slate-900 dark:text-slate-100">
              {health
                ? `${formatBytes(health.usageBytes)} / ${formatBytes(health.quotaBytes)}`
                : 'Checking...'}
            </span>
          </div>
          <div className="mt-1 flex items-center justify-between">
            <span className="text-slate-600 dark:text-slate-400">
              Persistence Status
            </span>
            <span className="font-medium text-slate-900 dark:text-slate-100">
              {health?.persisted === true
                ? 'Persistent (Protected)'
                : health?.persisted === false
                  ? 'Best-effort'
                  : 'Unavailable'}
            </span>
          </div>
          {health?.persisted === false && (
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleRequestPersist()}
              className="mt-2 text-[11px] font-semibold text-sky-700 underline hover:opacity-80 dark:text-sky-400"
            >
              Request Persistent Storage
            </button>
          )}
          {health?.isWebKitNonStandalone && (
            <p className="mt-2 rounded-md border border-amber-400/50 bg-amber-50 px-2 py-1.5 text-[11px] text-amber-950 dark:border-amber-500/30 dark:bg-amber-950/40 dark:text-amber-200">
              Safari evicts browser storage after 7 days without visits. Use{' '}
              <strong>Add to Home Screen / Dock</strong> or export a backup.
            </p>
          )}
        </div>

        {/* Cross-Browser File Export/Import */}
        <div className="space-y-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-2.5">
          <div className="flex items-center gap-1.5 font-semibold text-slate-900 dark:text-slate-100">
            <Lock className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
            <span>File Backup (.json / encrypted .chessvault)</span>
          </div>
          <input
            type="password"
            value={passphrase}
            onChange={(e) => setPassphrase(e.target.value)}
            placeholder="Optional passphrase for .chessvault (AES-256-GCM)"
            name="backupPassphrase"
            aria-label="Backup encryption passphrase"
            className="w-full rounded-md border border-slate-500 bg-[var(--bg-elevated)] px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-500 dark:text-slate-100 dark:placeholder:text-slate-400"
          />
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleExport()}
              data-testid="export-backup-btn"
              className="inline-flex items-center gap-1.5 rounded-md bg-blue-700 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-55 dark:bg-blue-600 dark:hover:bg-blue-500"
            >
              {busy === 'export' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Download className="h-3.5 w-3.5" />
              )}
              {passphrase.trim() ? 'Export .chessvault' : 'Export JSON'}
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleImport()}
              data-testid="import-backup-btn"
              className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-3 py-1.5 text-xs font-semibold text-slate-900 transition hover:bg-[var(--bg-hover)] disabled:opacity-55 dark:text-slate-100"
            >
              {busy === 'import' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Upload className="h-3.5 w-3.5" />
              )}
              Import &amp; Merge
            </button>
          </div>
          <p className="text-[10px] text-slate-600 dark:text-slate-400">
            Supports Apple iCloud Drive via your browser&apos;s native OS file picker.
          </p>
        </div>

        {/* Direct Browser-to-Cloud Backup */}
        <div className="space-y-2">
          <div className="flex items-center gap-1.5 font-semibold text-slate-900 dark:text-slate-100">
            <Cloud className="h-3.5 w-3.5 text-sky-700 dark:text-sky-400" />
            <span>Direct Browser-to-Cloud Sync (Zero Host Storage)</span>
          </div>
          {renderCloudRow(
            'dropbox',
            'Dropbox (Primary)',
            'Scoped App Folder (/Apps/LocalChessCoach/) · OAuth 2.0 PKCE',
            dropboxStatus,
            dropboxClientId,
            setDropboxClientId,
          )}
          {renderCloudRow(
            'gdrive',
            'Google Drive (Secondary)',
            'Non-sensitive drive.appdata scope · OAuth 2.0 PKCE',
            gdriveStatus,
            gdriveClientId,
            setGdriveClientId,
          )}
          <div className="text-[10px] text-slate-600 dark:text-slate-400">
            Microsoft OneDrive AppFolder sync is deferred (upstream Graph API restriction).
          </div>
        </div>

        {message && (
          <div className="rounded-md border border-emerald-400 bg-emerald-100 px-2.5 py-1.5 text-xs text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300">
            {message}
          </div>
        )}
        {error && (
          <div className="rounded-md border border-rose-400 bg-rose-100 px-2.5 py-1.5 text-xs text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
            {error}
          </div>
        )}
      </div>
    </details>
  );
}
