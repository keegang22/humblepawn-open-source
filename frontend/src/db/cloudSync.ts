/** Browser-only OAuth 2.0 PKCE sync to Dropbox App Folder and Google Drive appDataFolder (no backend token storage). */
import { importBackupFromText, serializeBackup, type ImportBackupSummary } from './backup';
import { db } from './schema';

export type CloudProviderId = 'dropbox' | 'gdrive';

interface OAuthStatePayload {
  provider: CloudProviderId;
  codeVerifier: string;
  clientId: string;
  redirectUri: string;
  state: string;
}

export interface CloudConnectionStatus {
  provider: CloudProviderId;
  connected: boolean;
  expiresAt: string | null;
  lastSyncedAt: string | null;
  clientIdConfigured: boolean;
}

const PKCE_SESSION_KEY = 'chess4_cloud_pkce_state';
const DROPBOX_BACKUP_PATH = '/chess4-backup-latest.json';
const GDRIVE_BACKUP_FILENAME = 'chess4-backup-latest.json';

function base64UrlEncode(bytes: Uint8Array): string {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

async function createPkcePair(): Promise<{ codeVerifier: string; codeChallenge: string }> {
  const randomBytes = new Uint8Array(32);
  crypto.getRandomValues(randomBytes);
  const codeVerifier = base64UrlEncode(randomBytes);
  const digest = await crypto.subtle.digest(
    'SHA-256',
    new TextEncoder().encode(codeVerifier),
  );
  const codeChallenge = base64UrlEncode(new Uint8Array(digest));
  return { codeVerifier, codeChallenge };
}

export function getEnvClientId(provider: CloudProviderId): string {
  if (provider === 'dropbox') {
    return (import.meta.env.VITE_DROPBOX_CLIENT_ID as string | undefined)?.trim() ?? '';
  }
  return (import.meta.env.VITE_GOOGLE_DRIVE_CLIENT_ID as string | undefined)?.trim() ?? '';
}

async function getStoredClientId(provider: CloudProviderId): Promise<string> {
  const envId = getEnvClientId(provider);
  if (envId) return envId;
  const meta = await db.syncMeta.get(`${provider}_client_id`);
  return meta?.value?.trim() ?? '';
}

export async function setStoredClientId(
  provider: CloudProviderId,
  clientId: string,
): Promise<void> {
  await db.syncMeta.put({
    key: `${provider}_client_id`,
    value: clientId.trim(),
    updatedAt: new Date().toISOString(),
  });
}

export async function getCloudStatus(
  provider: CloudProviderId,
): Promise<CloudConnectionStatus> {
  const [tokenMeta, expMeta, syncMeta, clientId] = await Promise.all([
    db.syncMeta.get(`${provider}_access_token`),
    db.syncMeta.get(`${provider}_expires_at`),
    db.syncMeta.get(`${provider}_last_sync_at`),
    getStoredClientId(provider),
  ]);

  const expiresAt = expMeta?.value ?? null;
  const isExpired = expiresAt ? Date.parse(expiresAt) <= Date.now() : false;
  const connected = Boolean(tokenMeta?.value && !isExpired);

  return {
    provider,
    connected,
    expiresAt,
    lastSyncedAt: syncMeta?.value ?? null,
    clientIdConfigured: clientId.length > 0,
  };
}

export async function disconnectCloudProvider(
  provider: CloudProviderId,
): Promise<void> {
  await db.syncMeta.bulkDelete([
    `${provider}_access_token`,
    `${provider}_expires_at`,
  ]);
}

/**
 * Start OAuth 2.0 PKCE flow directly in the browser (zero client secret, zero host storage).
 * - Dropbox: Scoped App Folder (/Apps/LocalChessCoach/)
 * - Google Drive: Non-sensitive drive.appdata scope only (never drive or drive.readonly)
 */
export async function startCloudOAuthPkce(
  provider: CloudProviderId,
  explicitClientId?: string,
): Promise<void> {
  const clientId = (explicitClientId ?? (await getStoredClientId(provider))).trim();
  if (!clientId) {
    throw new Error(
      provider === 'dropbox'
        ? 'Enter your Dropbox App Key (PKCE SPA) before connecting.'
        : 'Enter your Google OAuth Client ID before connecting.',
    );
  }
  if (explicitClientId) {
    await setStoredClientId(provider, clientId);
  }

  const { codeVerifier, codeChallenge } = await createPkcePair();
  const stateBytes = new Uint8Array(16);
  crypto.getRandomValues(stateBytes);
  const state = `${provider}:${base64UrlEncode(stateBytes)}`;
  const redirectUri = `${window.location.origin}${window.location.pathname}`;

  const payload: OAuthStatePayload = {
    provider,
    codeVerifier,
    clientId,
    redirectUri,
    state,
  };
  sessionStorage.setItem(PKCE_SESSION_KEY, JSON.stringify(payload));

  if (provider === 'dropbox') {
    const params = new URLSearchParams({
      client_id: clientId,
      response_type: 'code',
      code_challenge: codeChallenge,
      code_challenge_method: 'S256',
      token_access_type: 'offline',
      redirect_uri: redirectUri,
      state,
    });
    window.location.assign(`https://www.dropbox.com/oauth2/authorize?${params.toString()}`);
    return;
  }

  const params = new URLSearchParams({
    client_id: clientId,
    response_type: 'code',
    code_challenge: codeChallenge,
    code_challenge_method: 'S256',
    scope: 'https://www.googleapis.com/auth/drive.appdata',
    access_type: 'offline',
    prompt: 'consent',
    redirect_uri: redirectUri,
    state,
  });
  window.location.assign(`https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`);
}

/**
 * Complete PKCE code exchange if the current URL contains ?code=...&state=...
 */
export async function completeCloudOAuthCallbackIfPresent(): Promise<CloudProviderId | null> {
  const url = new URL(window.location.href);
  const code = url.searchParams.get('code');
  const state = url.searchParams.get('state');
  const rawSaved = sessionStorage.getItem(PKCE_SESSION_KEY);
  if (!code || !state || !rawSaved) return null;

  let saved: OAuthStatePayload;
  try {
    saved = JSON.parse(rawSaved) as OAuthStatePayload;
  } catch {
    sessionStorage.removeItem(PKCE_SESSION_KEY);
    return null;
  }

  // Reject mismatched state to block OAuth CSRF before clearing PKCE state.
  if (saved.state !== state) return null;
  sessionStorage.removeItem(PKCE_SESSION_KEY);

  // Strip OAuth query parameters from the URL cleanly
  url.searchParams.delete('code');
  url.searchParams.delete('state');
  url.searchParams.delete('scope');
  window.history.replaceState({}, document.title, url.toString());

  const tokenEndpoint =
    saved.provider === 'dropbox'
      ? 'https://api.dropboxapi.com/oauth2/token'
      : 'https://oauth2.googleapis.com/token';

  const body = new URLSearchParams({
    client_id: saved.clientId,
    grant_type: 'authorization_code',
    code,
    code_verifier: saved.codeVerifier,
    redirect_uri: saved.redirectUri,
  });

  const resp = await fetch(tokenEndpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: body.toString(),
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(`Cloud OAuth token exchange failed (${resp.status}): ${errText}`);
  }

  const tokenJson = (await resp.json()) as {
    access_token: string;
    expires_in?: number;
  };
  const now = new Date();
  const expiresAt = new Date(
    now.getTime() + (tokenJson.expires_in ?? 3600) * 1000,
  ).toISOString();

  await db.syncMeta.bulkPut([
    {
      key: `${saved.provider}_access_token`,
      value: tokenJson.access_token,
      updatedAt: now.toISOString(),
    },
    {
      key: `${saved.provider}_expires_at`,
      value: expiresAt,
      updatedAt: now.toISOString(),
    },
  ]);

  return saved.provider;
}

async function requireAccessToken(provider: CloudProviderId): Promise<string> {
  const status = await getCloudStatus(provider);
  if (!status.connected) {
    throw new Error(
      `${provider === 'dropbox' ? 'Dropbox' : 'Google Drive'} session expired or not connected.`,
    );
  }
  const meta = await db.syncMeta.get(`${provider}_access_token`);
  if (!meta?.value) {
    throw new Error('Missing cloud access token.');
  }
  return meta.value;
}

export async function uploadBackupToCloud(
  provider: CloudProviderId,
  passphrase?: string,
  options?: { isSignedIn?: boolean },
): Promise<{ syncedAt: string; gameCount: number }> {
  const token = await requireAccessToken(provider);
  const { blob, payload } = await serializeBackup(passphrase, options);
  const syncedAt = new Date().toISOString();

  if (provider === 'dropbox') {
    const resp = await fetch('https://content.dropboxapi.com/2/files/upload', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/octet-stream',
        'Dropbox-API-Arg': JSON.stringify({
          path: DROPBOX_BACKUP_PATH,
          mode: 'overwrite',
          mute: true,
        }),
      },
      body: blob,
    });
    if (!resp.ok) {
      throw new Error(`Dropbox upload failed (${resp.status}).`);
    }
  } else {
    // Google Drive appDataFolder: check for existing file, then update or create
    const listResp = await fetch(
      `https://www.googleapis.com/drive/v3/files?spaces=appDataFolder&q=name='${GDRIVE_BACKUP_FILENAME}'&fields=files(id,name)`,
      { headers: { Authorization: `Bearer ${token}` } },
    );
    if (!listResp.ok) {
      throw new Error(`Google Drive list failed (${listResp.status}).`);
    }
    const listData = (await listResp.json()) as { files?: Array<{ id: string }> };
    const existingId = listData.files?.[0]?.id;

    const metadata = existingId
      ? { name: GDRIVE_BACKUP_FILENAME }
      : { name: GDRIVE_BACKUP_FILENAME, parents: ['appDataFolder'] };
    const form = new FormData();
    form.append(
      'metadata',
      new Blob([JSON.stringify(metadata)], { type: 'application/json' }),
    );
    form.append('file', blob);

    const uploadUrl = existingId
      ? `https://www.googleapis.com/upload/drive/v3/files/${existingId}?uploadType=multipart`
      : 'https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart';
    const uploadResp = await fetch(uploadUrl, {
      method: existingId ? 'PATCH' : 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: form,
    });
    if (!uploadResp.ok) {
      throw new Error(`Google Drive upload failed (${uploadResp.status}).`);
    }
  }

  await db.syncMeta.put({
    key: `${provider}_last_sync_at`,
    value: syncedAt,
    updatedAt: syncedAt,
  });

  return { syncedAt, gameCount: payload.gameCount };
}

export async function restoreBackupFromCloud(
  provider: CloudProviderId,
  passphrase?: string,
): Promise<ImportBackupSummary> {
  const token = await requireAccessToken(provider);
  let rawText = '';

  if (provider === 'dropbox') {
    const resp = await fetch('https://content.dropboxapi.com/2/files/download', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'Dropbox-API-Arg': JSON.stringify({ path: DROPBOX_BACKUP_PATH }),
      },
    });
    if (!resp.ok) {
      throw new Error(`Dropbox download failed (${resp.status}).`);
    }
    rawText = await resp.text();
  } else {
    const listResp = await fetch(
      `https://www.googleapis.com/drive/v3/files?spaces=appDataFolder&q=name='${GDRIVE_BACKUP_FILENAME}'&fields=files(id,name)`,
      { headers: { Authorization: `Bearer ${token}` } },
    );
    if (!listResp.ok) {
      throw new Error(`Google Drive list failed (${listResp.status}).`);
    }
    const listData = (await listResp.json()) as { files?: Array<{ id: string }> };
    const fileId = listData.files?.[0]?.id;
    if (!fileId) {
      throw new Error('No HumblePawn backup found in Google Drive App Data.');
    }
    const dlResp = await fetch(
      `https://www.googleapis.com/drive/v3/files/${fileId}?alt=media`,
      { headers: { Authorization: `Bearer ${token}` } },
    );
    if (!dlResp.ok) {
      throw new Error(`Google Drive download failed (${dlResp.status}).`);
    }
    rawText = await dlResp.text();
  }

  const summary = await importBackupFromText(rawText, passphrase);
  await db.syncMeta.put({
    key: `${provider}_last_sync_at`,
    value: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
  });
  return summary;
}
