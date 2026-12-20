/** Export/import local JSON and PBKDF2+AES-256-GCM .chessvault backups; v2 copies stay isolated from server records. */
import { fetchChessHistory, fetchGuestHistory } from '../api/client';
import { saveImportedHistory } from '../storage/chessHistory';
import {
  describeHistory,
  readHistoryFile,
  type HistoryBackup,
  type HistoryFile,
  type LegacyBackup,
} from './historyFormat';
import {
  db,
  type FSRSDrillCard,
} from './schema';

const DEVICE_ID_META_KEY = 'deviceId';
const PBKDF2_ITERATIONS = 600_000;
const SALT_BYTES = 16;
const IV_BYTES = 12;

export type ChessBackupPayload = LegacyBackup;

export interface EncryptedChessVaultEnvelope {
  format: 'chessvault';
  schemaVersion: 1 | 2;
  exportedAt: string;
  deviceId: string;
  gameCount: number;
  kdf: 'PBKDF2-SHA256';
  iterations: number;
  cipher: 'AES-256-GCM';
  saltB64: string;
  ivB64: string;
  ciphertextB64: string;
}

export type BackupDocument = HistoryBackup | LegacyBackup | EncryptedChessVaultEnvelope;

export interface ImportBackupSummary {
  gamesMerged: number;
  analysesMerged: number;
  coachCacheMerged: number;
  drillCardsMerged: number;
  leakSnapshotsMerged: number;
  exportedAt: string;
  deviceId: string;
  importedAsCopy: boolean;
}

interface SaveFilePickerWindow extends Window {
  showSaveFilePicker?: (options?: {
    suggestedName?: string;
    types?: Array<{
      description?: string;
      accept: Record<string, string[]>;
    }>;
  }) => Promise<{
    createWritable: () => Promise<{
      write: (data: Blob) => Promise<void>;
      close: () => Promise<void>;
    }>;
  }>;
  showOpenFilePicker?: (options?: {
    multiple?: boolean;
    types?: Array<{
      description?: string;
      accept: Record<string, string[]>;
    }>;
  }) => Promise<Array<{ getFile: () => Promise<File> }>>;
}

function bytesToB64(bytes: Uint8Array): string {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

function b64ToBytes(b64: string): Uint8Array<ArrayBuffer> {
  const binary = atob(b64);
  const buffer = new ArrayBuffer(binary.length);
  const bytes = new Uint8Array(buffer);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

async function getOrCreateDeviceId(): Promise<string> {
  const existing = await db.syncMeta.get(DEVICE_ID_META_KEY);
  if (existing?.value) return existing.value;
  const generated =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `dev-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  await db.syncMeta.put({
    key: DEVICE_ID_META_KEY,
    value: generated,
    updatedAt: new Date().toISOString(),
  });
  return generated;
}

async function deriveAesKey(
  passphrase: string,
  salt: Uint8Array<ArrayBuffer>,
  iterations: number,
  usage: KeyUsage[],
): Promise<CryptoKey> {
  const encoder = new TextEncoder();
  const baseKey = await crypto.subtle.importKey(
    'raw',
    encoder.encode(passphrase),
    'PBKDF2',
    false,
    ['deriveKey'],
  );
  return crypto.subtle.deriveKey(
    {
      name: 'PBKDF2',
      salt,
      iterations,
      hash: 'SHA-256',
    },
    baseKey,
    { name: 'AES-GCM', length: 256 },
    false,
    usage,
  );
}

export async function buildBackupPayload(): Promise<ChessBackupPayload> {
  const deviceId = await getOrCreateDeviceId();
  const [games, analyses, coachCache, drillCards, leakSnapshots, syncMeta] =
    await Promise.all([
      db.games.toArray(),
      db.analyses.toArray(),
      db.coachCache.toArray(),
      db.drillCards.toArray(),
      db.leakSnapshots.toArray(),
      db.syncMeta.toArray(),
    ]);

  return {
    schemaVersion: 1,
    exportedAt: new Date().toISOString(),
    deviceId,
    gameCount: games.length,
    tables: {
      games,
      analyses,
      coachCache,
      drillCards,
      leakSnapshots,
      syncMeta: syncMeta.filter(
        // Exclude cloud OAuth tokens and client IDs from portable backups.
        (entry) =>
          !entry.key.startsWith('dropbox_') &&
          !entry.key.startsWith('gdrive_'),
      ),
    },
  };
}

export async function buildHistoryBackupPayload(options?: {
  isSignedIn?: boolean;
}): Promise<HistoryBackup> {
  const deviceId = await getOrCreateDeviceId();
  const history = options?.isSignedIn
    ? await fetchChessHistory()
    : await fetchGuestHistory();
  const payload: HistoryBackup = {
    schemaVersion: 2,
    exportedAt: new Date().toISOString(),
    deviceId,
    gameCount: history.games.length,
    history,
  };
  readHistoryFile(payload);
  return payload;
}

export async function serializeBackup(
  passphrase?: string,
  options?: { isSignedIn?: boolean },
): Promise<{
  blob: Blob;
  filename: string;
  payload: HistoryBackup;
}> {
  const payload = await buildHistoryBackupPayload(options);
  const dateStamp = payload.exportedAt.slice(0, 10);

  if (passphrase && passphrase.trim().length > 0) {
    const salt = new Uint8Array(new ArrayBuffer(SALT_BYTES));
    const iv = new Uint8Array(new ArrayBuffer(IV_BYTES));
    crypto.getRandomValues(salt);
    crypto.getRandomValues(iv);
    const key = await deriveAesKey(passphrase, salt, PBKDF2_ITERATIONS, [
      'encrypt',
    ]);
    const plaintext = new TextEncoder().encode(JSON.stringify(payload));
    const ciphertext = new Uint8Array(
      await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, plaintext),
    );
    const envelope: EncryptedChessVaultEnvelope = {
      format: 'chessvault',
      schemaVersion: 2,
      exportedAt: payload.exportedAt,
      deviceId: payload.deviceId,
      gameCount: payload.gameCount,
      kdf: 'PBKDF2-SHA256',
      iterations: PBKDF2_ITERATIONS,
      cipher: 'AES-256-GCM',
      saltB64: bytesToB64(salt),
      ivB64: bytesToB64(iv),
      ciphertextB64: bytesToB64(ciphertext),
    };
    return {
      blob: new Blob([JSON.stringify(envelope, null, 2)], {
        type: 'application/json',
      }),
      filename: `chess4-backup-${dateStamp}.chessvault`,
      payload,
    };
  }

  return {
    blob: new Blob([JSON.stringify(payload, null, 2)], {
      type: 'application/json',
    }),
    filename: `chess4-backup-${dateStamp}.json`,
    payload,
  };
}

/**
 * Feature-detect window.showSaveFilePicker (Chromium); fall back transparently
 * to URL.createObjectURL(blob) + <a download> on Firefox and Safari.
 */
export async function saveBackupFile(
  passphrase?: string,
  options?: { isSignedIn?: boolean },
): Promise<{
  filename: string;
  gameCount: number;
  encrypted: boolean;
}> {
  const { blob, filename, payload } = await serializeBackup(passphrase, options);
  const pickerWin = window as SaveFilePickerWindow;

  if (typeof pickerWin.showSaveFilePicker === 'function') {
    try {
      const handle = await pickerWin.showSaveFilePicker({
        suggestedName: filename,
        types: [
          {
            description: passphrase ? 'Encrypted ChessVault Backup' : 'JSON Backup',
            accept: {
              'application/json': passphrase ? ['.chessvault', '.json'] : ['.json'],
            },
          },
        ],
      });
      const writable = await handle.createWritable();
      await writable.write(blob);
      await writable.close();
      return {
        filename,
        gameCount: payload.gameCount,
        encrypted: Boolean(passphrase && passphrase.trim().length > 0),
      };
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        throw err;
      }
      // Fall back to anchor download if File System Access fails
    }
  }

  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  setTimeout(() => URL.revokeObjectURL(url), 1000);

  return {
    filename,
    gameCount: payload.gameCount,
    encrypted: Boolean(passphrase && passphrase.trim().length > 0),
  };
}

/**
 * Feature-detect showOpenFilePicker; fall back transparently to <input type="file">.
 */
export async function pickBackupFile(): Promise<File | null> {
  const pickerWin = window as SaveFilePickerWindow;
  if (typeof pickerWin.showOpenFilePicker === 'function') {
    try {
      const handles = await pickerWin.showOpenFilePicker({
        multiple: false,
        types: [
          {
            description: 'HumblePawn Backup (.json, .chessvault)',
            accept: { 'application/json': ['.json', '.chessvault'] },
          },
        ],
      });
      if (handles.length > 0) {
        return await handles[0].getFile();
      }
      return null;
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        return null;
      }
    }
  }

  return new Promise<File | null>((resolve) => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.json,.chessvault,application/json';
    input.style.display = 'none';
    input.onchange = () => {
      const file = input.files?.[0] ?? null;
      document.body.removeChild(input);
      resolve(file);
    };
    input.oncancel = () => {
      document.body.removeChild(input);
      resolve(null);
    };
    document.body.appendChild(input);
    input.click();
  });
}

function isEncryptedEnvelope(doc: unknown): doc is EncryptedChessVaultEnvelope {
  if (!doc || typeof doc !== 'object') return false;
  const obj = doc as Record<string, unknown>;
  return obj.format === 'chessvault' && typeof obj.ciphertextB64 === 'string';
}

export async function parseBackupText(
  rawText: string,
  passphrase?: string,
): Promise<HistoryFile> {
  const parsed: unknown = JSON.parse(rawText);

  if (isEncryptedEnvelope(parsed)) {
    if (!passphrase || passphrase.trim().length === 0) {
      throw new Error('This .chessvault backup is encrypted. Enter its passphrase to import.');
    }
    const salt = b64ToBytes(parsed.saltB64);
    const iv = b64ToBytes(parsed.ivB64);
    const ciphertext = b64ToBytes(parsed.ciphertextB64);
    const key = await deriveAesKey(
      passphrase,
      salt,
      parsed.iterations || PBKDF2_ITERATIONS,
      ['decrypt'],
    );
    let decryptedBuffer: ArrayBuffer;
    try {
      decryptedBuffer = await crypto.subtle.decrypt(
        { name: 'AES-GCM', iv },
        key,
        ciphertext,
      );
    } catch {
      throw new Error('Incorrect passphrase or corrupted .chessvault file.');
    }
    const innerText = new TextDecoder().decode(decryptedBuffer);
    const innerDoc: unknown = JSON.parse(innerText);
    return readHistoryFile(innerDoc);
  }

  return readHistoryFile(parsed);
}

/**
 * Validate imported backups via readHistoryFile.
 * - schemaVersion 2 / raw ChessHistoryArchive copies are stored separately in
 *   the browser archive store so authoritative server games, stats, and review
 *   scheduling remain untouched.
 * - Legacy schemaVersion 1 backups merge into LocalChessCoachDB via bulkPut.
 */
export async function importBackupFromText(
  rawText: string,
  passphrase?: string,
): Promise<ImportBackupSummary> {
  const file = await parseBackupText(rawText, passphrase);

  if (!('schemaVersion' in file) || file.schemaVersion === 2) {
    const archive = 'schemaVersion' in file ? file.history : file;
    const info = describeHistory(file);
    await saveImportedHistory(archive);
    return {
      gamesMerged: info.games.length,
      analysesMerged: info.analyses,
      coachCacheMerged: 0,
      drillCardsMerged: info.drills,
      leakSnapshotsMerged: 0,
      exportedAt: info.date,
      deviceId: 'schemaVersion' in file ? file.deviceId : archive.user_id,
      importedAsCopy: true,
    };
  }

  const { games, analyses, coachCache, drillCards, leakSnapshots } = file.tables;

  await db.transaction(
    'rw',
    [db.games, db.analyses, db.coachCache, db.drillCards, db.leakSnapshots],
    async () => {
      if (games.length > 0) {
        await db.games.bulkPut(games);
      }
      if (analyses.length > 0) {
        await db.analyses.bulkPut(analyses);
      }
      if (coachCache.length > 0) {
        await db.coachCache.bulkPut(coachCache);
      }
      if (drillCards.length > 0) {
        const existingCards = await db.drillCards.bulkGet(
          drillCards.map((c) => c.cardId),
        );
        const mergedCards: FSRSDrillCard[] = drillCards.map((incoming, idx) => {
          const current = existingCards[idx];
          if (!current) return incoming;
          const currentReview = current.lastReviewAt ?? '';
          const incomingReview = incoming.lastReviewAt ?? '';
          // Last-review-wins merge prevents older backups from regressing FSRS progress.
          return incomingReview >= currentReview ? incoming : current;
        });
        await db.drillCards.bulkPut(mergedCards);
      }
      if (leakSnapshots.length > 0) {
        await db.leakSnapshots.bulkPut(leakSnapshots);
      }
    },
  );

  return {
    gamesMerged: games.length,
    analysesMerged: analyses.length,
    coachCacheMerged: coachCache.length,
    drillCardsMerged: drillCards.length,
    leakSnapshotsMerged: leakSnapshots.length,
    exportedAt: file.exportedAt,
    deviceId: file.deviceId,
    importedAsCopy: false,
  };
}
