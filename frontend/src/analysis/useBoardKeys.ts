/** Window keyboard shortcuts for the Analysis tab (arrows, Home/End, F flip, Esc unwind); ignores inputs and open dialogs. */
import { useEffect } from "react";
import type { Review } from "./useReview";
import type { WorkspaceControls } from "../workspace/useWorkspace";

export function useBoardKeys(review: Review, controls: WorkspaceControls) {
  const {
    activeWhatIfKey, clampedPly, goToPly, handleCloseWhatIf, maxPly, setOrientation,
    variationPlayback, setVariationPlayback,
  } = review;
  const { activeTab, dialogOpen, isFullscreen, setIsFullscreen } = controls;
  // Keyboard shortcuts: Left/Right arrows, Home/End, F to flip board, Escape
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (
        activeTab !== "analysis" ||
        dialogOpen || e.defaultPrevented || e.altKey || e.metaKey || e.ctrlKey
      ) {
        return;
      }
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (e.key === "Escape") {
        // Unwind overlays innermost-first: variation playback -> What-If -> fullscreen.
        if (variationPlayback) {
          e.preventDefault();
          setVariationPlayback(null);
        } else if (activeWhatIfKey) {
          e.preventDefault();
          handleCloseWhatIf();
        } else if (isFullscreen) {
          e.preventDefault();
          setIsFullscreen(false);
        }
        return;
      }
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        if (variationPlayback) {
          setVariationPlayback((prev) =>
            prev
              ? { ...prev, stepIndex: Math.max(-1, prev.stepIndex - 1) }
              : null,
          );
        } else {
          goToPly(clampedPly - 1);
        }
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        if (variationPlayback) {
          setVariationPlayback((prev) =>
            prev
              ? {
                  ...prev,
                  stepIndex: Math.min(
                    prev.movesSan.length - 1,
                    prev.stepIndex + 1,
                  ),
                }
              : null,
          );
        } else {
          goToPly(clampedPly + 1);
        }
      } else if (e.key === "Home") {
        e.preventDefault();
        goToPly(0);
      } else if (e.key === "End") {
        e.preventDefault();
        goToPly(maxPly);
      } else if (e.key === "f" || e.key === "F") {
        if (!e.ctrlKey && !e.metaKey && !e.altKey) {
          e.preventDefault();
          setOrientation((prev) => (prev === "white" ? "black" : "white"));
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    activeTab,
    activeWhatIfKey,
    dialogOpen,
    clampedPly,
    goToPly,
    handleCloseWhatIf,
    isFullscreen,
    maxPly,
    setIsFullscreen,
    setOrientation,
    setVariationPlayback,
    variationPlayback,
  ]);
}
