/** Lets any screen open the Wallet that lives in the header. */
export const OPEN_WALLET_EVENT = "humblepawn:open-wallet";

export function openWallet(): void {
  window.dispatchEvent(new Event(OPEN_WALLET_EVENT));
}
