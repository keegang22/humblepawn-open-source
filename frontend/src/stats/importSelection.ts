export function importCount(preset: string, custom: string) {
  if (preset === "all") return null;
  const text = preset === "custom" ? custom : preset;
  const value = Number(text);
  return /^\d+$/.test(text) && Number.isSafeInteger(value) && value > 0 ? value : 0;
}
