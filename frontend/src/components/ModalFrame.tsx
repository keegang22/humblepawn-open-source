import { useLayoutEffect, useRef, type KeyboardEvent, type ReactNode } from "react";

const tabStops = "a[href], button, input, select, textarea, summary, [tabindex], [contenteditable='true'], iframe";
const openDialogs: HTMLDialogElement[] = [];
let restoreOverflow = "";

function getTabStops(root: HTMLElement | ShadowRoot): HTMLElement[] {
  const stops: HTMLElement[] = [];
  for (const element of root.querySelectorAll<HTMLElement>("*")) {
    if (element.matches(tabStops) && element.tabIndex >= 0 &&
        !element.matches(":disabled") && element.checkVisibility({ visibilityProperty: true })) {
      stops.push(element);
    }
    if (element.shadowRoot) stops.push(...getTabStops(element.shadowRoot));
  }
  return stops;
}

interface ModalFrameProps {
  titleId: string;
  onClose: () => void;
  className: string;
  children: ReactNode;
  initialFocus?: string;
  dismissOnBackdrop?: boolean;
  dismissOnEscape?: boolean;
  "data-legal-dialog"?: boolean;
}

export function ModalFrame({
  titleId,
  onClose,
  className,
  children,
  initialFocus,
  dismissOnBackdrop = true,
  dismissOnEscape = true,
  "data-legal-dialog": legalDialog,
}: ModalFrameProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const pressedBackdrop = useRef(false);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const invoker = document.activeElement;
    const title = document.getElementById(titleId);
    if (title) title.tabIndex = -1;
    dialog.showModal();
    const body = document.body;
    if (openDialogs.length === 0) {
      restoreOverflow = body.style.overflow;
      body.style.overflow = "hidden";
    }
    openDialogs.push(dialog);
    const firstFocus = initialFocus ? dialog.querySelector<HTMLElement>(initialFocus) : title;
    (firstFocus ?? title)?.focus();

    return () => {
      const wasTopmost = openDialogs.at(-1) === dialog;
      openDialogs.splice(openDialogs.indexOf(dialog), 1);
      dialog.close();
      if (openDialogs.length === 0) body.style.overflow = restoreOverflow;
      if (!wasTopmost) return;
      if (invoker instanceof HTMLElement && invoker !== body && invoker.isConnected) {
        invoker.focus({ preventScroll: true });
      } else if (openDialogs.length === 0 && document.activeElement === body) {
        document.querySelector<HTMLElement>('[data-testid="profile-menu-trigger"]')
          ?.focus({ preventScroll: true });
      }
    };
  }, [initialFocus, titleId]);

  function dismissFromKeyboard(dialog: HTMLDialogElement) {
    if (dismissOnEscape && openDialogs.at(-1) === dialog) onClose();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDialogElement>) {
    event.stopPropagation();
    if (event.defaultPrevented) return;
    if (event.key === "Escape") {
      // The browser can group multiple dialogs into one native Escape dismissal.
      event.preventDefault();
      dismissFromKeyboard(event.currentTarget);
      return;
    }
    if (event.key !== "Tab") return;
    const stops = getTabStops(event.currentTarget);
    const first = stops[0];
    const last = stops.at(-1);
    const active = event.nativeEvent.composedPath()[0];
    const boundary = event.shiftKey ? first : last;
    if (!first || active === boundary || (event.shiftKey && !stops.includes(active as HTMLElement))) {
      event.preventDefault();
      (event.shiftKey ? last : first)?.focus();
    }
  }

  return (
    <dialog
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      data-legal-dialog={legalDialog}
      className={`fixed inset-0 m-auto max-h-[85dvh] w-[calc(100%-1rem)] overflow-hidden rounded-xl border border-line-strong bg-surface text-ink shadow-2xl backdrop:bg-black/65 backdrop:backdrop-blur-xs sm:w-[calc(100%-2rem)] ${className}`}
      onKeyDown={handleKeyDown}
      onCancel={(event) => {
        event.preventDefault();
        event.stopPropagation();
        dismissFromKeyboard(event.currentTarget);
      }}
      onPointerDown={(event) => {
        pressedBackdrop.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (dismissOnBackdrop && pressedBackdrop.current && event.target === event.currentTarget) {
          const bounds = event.currentTarget.getBoundingClientRect();
          if (event.clientX < bounds.left || event.clientX > bounds.right ||
              event.clientY < bounds.top || event.clientY > bounds.bottom) onClose();
        }
        pressedBackdrop.current = false;
      }}
    >
      {children}
    </dialog>
  );
}
