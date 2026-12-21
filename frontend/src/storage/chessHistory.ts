/** IndexedDB archive store (chess4-history) keeping signed-in snapshots and isolated imported backup copies. */
import { fetchChessHistory } from "../api/client";
import type { ChessHistoryArchive } from "../types/api";

const ARCHIVES = "archives";

function openHistory(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("chess4-history", 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore(ARCHIVES, { keyPath: "user_id" });
    };
    request.onerror = () => reject(request.error);
    request.onsuccess = () => resolve(request.result);
  });
}

export async function saveChessHistory(userId: string): Promise<ChessHistoryArchive> {
  const archive = await fetchChessHistory();
  // Guard against persisting another account's archive if auth changed mid-fetch.
  if (archive.user_id !== userId) throw new Error("The signed-in account changed. Try again.");
  const db = await openHistory();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(ARCHIVES, "readwrite");
      const archives = tx.objectStore(ARCHIVES);
      const current = archives.get(userId);
      current.onsuccess = () => {
        const saved = current.result as ChessHistoryArchive | undefined;
        // Monotonic timestamp check prevents stale snapshots from overwriting newer history.
        if (!saved || saved.archived_at <= archive.archived_at) archives.put(archive);
      };
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error ?? new Error("Browser archive write was interrupted."));
    });
    return archive;
  } finally {
    db.close();
  }
}

export async function saveImportedHistory(archive: ChessHistoryArchive): Promise<ChessHistoryArchive> {
  // Namespace imported copies under import:* so they never collide with live user_id snapshots.
  const importedKey = `import:${archive.user_id}:${archive.archived_at}`;
  const label = archive.username.endsWith(" (imported)")
    ? archive.username
    : `${archive.username} (imported)`;
  const copy: ChessHistoryArchive = {
    ...archive,
    user_id: importedKey,
    username: label,
  };
  const db = await openHistory();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(ARCHIVES, "readwrite");
      tx.objectStore(ARCHIVES).put(copy);
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error ?? new Error("Browser archive write was interrupted."));
    });
    return copy;
  } finally {
    db.close();
  }
}

export async function readChessHistory(): Promise<ChessHistoryArchive[]> {
  const db = await openHistory();
  try {
    return await new Promise((resolve, reject) => {
      const request = db.transaction(ARCHIVES, "readonly").objectStore(ARCHIVES).getAll();
      request.onsuccess = () => resolve(request.result as ChessHistoryArchive[]);
      request.onerror = () => reject(request.error);
    });
  } finally {
    db.close();
  }
}

export function downloadHistory(archive: ChessHistoryArchive) {
  const content = new Blob([JSON.stringify(archive, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(content);
  const link = document.createElement("a");
  link.href = url;
  link.download = "chess4-history.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

