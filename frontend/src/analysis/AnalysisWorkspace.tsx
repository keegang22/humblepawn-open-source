/** Main analysis tab layout wiring board review, eval bar/graph, move list, coach card, local engines, and What-If chat. */
import { useEffect, useRef } from "react";
import { RotateCcw } from "lucide-react";
import { ChessBoardView } from "../components/ChessBoardView";
import { CoachSidebar } from "../components/CoachSidebar";
import { EvalBar } from "../components/EvalBar";
import { EvalGraph } from "../components/EvalGraph";
import { EngineDownloadBanner } from "../components/EngineDownloadBanner";
import { LocalEnginePanel } from "../components/LocalEnginePanel";
import { MoveListPanel } from "../components/MoveListPanel";
import { WhatIfChat } from "../components/WhatIfChat";
import type { Account } from "../workspace/useAccount";
import type { GameAnalysis } from "../workspace/useGameAnalysis";
import type { WorkspaceControls } from "../workspace/useWorkspace";
import { BoardControls, BoardHeader } from "./BoardControls";
import { useBoardKeys } from "./useBoardKeys";
import { useEvaluation } from "./useEvaluation";
import { useMaiaCalibration, type MaiaCalibrationProviders } from "./useMaiaCalibration";
import { useReview } from "./useReview";

export function AnalysisWorkspace({ game, controls, account }: {
  game: GameAnalysis;
  controls: WorkspaceControls;
  account: Account;
}) {
  const { activeGame, analysisJob, runAnalysisStream } = game;
  const { isFullscreen, showSettings, setPastePgnOpen } = controls;
  const maiaProvidersRef = useRef<MaiaCalibrationProviders | null>(null);
  const review = useReview(game, account, controls, maiaProvidersRef);
  useBoardKeys(review, controls);
  const evaluation = useEvaluation(
    review, activeGame, account.settings?.user_elo ?? 1500, controls.activeTab === "analysis",
  );
  const {
    activeCriticalMoment, activeRecallMode, isRecallLocked, recallNote, setRecallNote,
    handleRevealRecall, activeRecallAttempt, recallViewState, setRecallViewState,
    handleAskWhatIfForCandidate, isExplaining, explainError, handleExplainMove, goToPly,
    variationPlayback, handleSelectCoachingVariation, activeWhatIfThread, handleCloseWhatIf,
    explorePosition, clearExploration, exploreLastSan, displayedPosition,
    handleUserMove, clampedPly, boardPly, boardMaxPly, orientation, whatIfSubmittingKey, whatIfViewState,
    setWhatIfViewState, handleWhatIfDraftChange, handleSubmitWhatIf, handleSelectWhatIfVariation,
  } = review;
  const {
    evalBarWinPctWhite, evalBarSource, semanticArrows, analysisElo,
    localStockfishEnabled, setLocalStockfishEnabled, browserStockfish,
    localMaiaEnabled, setLocalMaiaEnabled, browserMaia3,
    enginePrefs, updateEnginePrefs,
  } = evaluation;
  const maiaCalibration = useMaiaCalibration({
    activeGame,
    timeline: review.timeline,
    userElo: analysisElo,
    enabled: localMaiaEnabled && controls.activeTab === "analysis" && !isRecallLocked,
    requiresOptIn: Boolean(browserMaia3.warning?.requiresOptIn),
    prefs: enginePrefs,
    tierId: browserMaia3.tierId,
  });
  useEffect(() => {
    maiaProvidersRef.current = maiaCalibration.providers;
  }, [maiaCalibration.providers]);
  const enrichedActiveMoment = maiaCalibration.enrichMoment(activeCriticalMoment);
  const topPlayerName =
    orientation === "white"
      ? (activeGame?.black && activeGame.black !== "?" ? activeGame.black : "Black")
      : (activeGame?.white && activeGame.white !== "?" ? activeGame.white : "White");
  const bottomPlayerName =
    orientation === "white"
      ? (activeGame?.white && activeGame.white !== "?" ? activeGame.white : "White")
      : (activeGame?.black && activeGame.black !== "?" ? activeGame.black : "Black");

  const coach = (
    <CoachSidebar
      game={activeGame}
      currentPly={clampedPly}
      activeMoment={enrichedActiveMoment.moment}
      onDeviceMaiaSource={enrichedActiveMoment.onDeviceSource}
      activeRecallMode={activeRecallMode}
      isRecallLocked={isRecallLocked}
      recallNote={recallNote}
      onRecallNoteChange={setRecallNote}
      onRevealRecall={handleRevealRecall}
      recallAttempt={activeRecallAttempt}
      recallViewState={recallViewState}
      onToggleRecallViewState={setRecallViewState}
      onAskWhatIfForCandidate={handleAskWhatIfForCandidate}
      isExplaining={isExplaining}
      explainError={explainError}
      onExplainMove={(ply, force) =>
        void handleExplainMove(ply, force)
      }
      onSelectPly={goToPly}
      variationPlayback={variationPlayback}
      onSelectVariationMove={handleSelectCoachingVariation}
    />
  );
  const analyze = activeGame ? () => void runAnalysisStream(
    activeGame.game_id, `${activeGame.white} vs ${activeGame.black}`, Boolean(activeGame.is_ephemeral),
  ) : undefined;

  return (
    <div className="flex min-w-0 flex-1 flex-col overflow-y-auto lg:flex-row lg:overflow-hidden">
      {/* Center Board Column */}
      <div
        className={`flex min-w-0 shrink-0 flex-col items-center justify-center gap-2 ${
          isFullscreen
            ? "h-dvh flex-1 overflow-y-auto p-3"
            : "p-2.5 sm:p-3 lg:min-h-0 lg:flex-1 lg:justify-between lg:overflow-y-auto lg:px-4 lg:py-2"
        }`}
      >
        <div
          className={`flex w-full flex-col justify-center gap-1.5 ${
            isFullscreen ? "max-w-[920px] flex-1" : "max-w-[680px] lg:flex-1"
          }`}
        >
          <EngineDownloadBanner />
          <BoardHeader review={review} controls={controls} />

          {/* Top Player Bar */}
          <div className="flex items-center justify-between px-1 text-xs sm:pl-10">
            <div className="flex min-w-0 items-center gap-2">
              <span
                className={`h-3 w-3 rounded-xs border ${
                  orientation === "white"
                    ? "border-slate-500 bg-slate-900"
                    : "border-slate-400 bg-slate-100"
                }`}
              />
              <span className="truncate font-semibold text-slate-900 dark:text-slate-100">
                {topPlayerName}
              </span>
              {activeGame?.is_ephemeral && (
                <span className="rounded-full border border-amber-400 bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300">
                  Temporary PGN
                </span>
              )}
            </div>
            {activeWhatIfThread && !variationPlayback ? (
              <button
                type="button"
                onClick={handleCloseWhatIf}
                className="inline-flex items-center gap-1 rounded-full border border-violet-400 bg-violet-100 px-2.5 py-0.5 text-[11px] font-medium text-violet-900 hover:bg-violet-200 dark:border-violet-500/45 dark:bg-violet-500/15 dark:text-violet-300 dark:hover:bg-violet-500/25"
              >
                <RotateCcw className="h-3 w-3" />
                What-If · {activeWhatIfThread.candidateMoveSan} ·
                Return
              </button>
            ) : explorePosition && !variationPlayback ? (
              <button
                type="button"
                onClick={clearExploration}
                className="inline-flex items-center gap-1 rounded-full border border-amber-400 bg-amber-100 px-2.5 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-200 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300 dark:hover:bg-amber-500/25"
              >
                <RotateCcw className="h-3 w-3" />
                Exploring {exploreLastSan ?? ""} · Reset
              </button>
            ) : null}
          </div>

          {/* Eval Bar + Board */}
          <div className="flex items-stretch justify-center gap-2.5">
            <EvalBar
              winPctWhite={evalBarWinPctWhite}
              orientation={orientation}
              hidden={isRecallLocked}
              source={evalBarSource}
            />
            <ChessBoardView
              fen={displayedPosition.fen}
              orientation={orientation}
              turnColor={displayedPosition.turn}
              lastMove={displayedPosition.lastMove}
              check={displayedPosition.check}
              legalDests={displayedPosition.legalDests}
              autoShapes={semanticArrows}
              onUserMove={handleUserMove}
              fullscreen={isFullscreen}
            />
          </div>

          {/* Bottom Player Bar */}
          <div className="flex items-center justify-between px-1 text-xs sm:pl-10">
            <div className="flex min-w-0 items-center gap-2">
              <span
                className={`h-3 w-3 rounded-xs border ${
                  orientation === "white"
                    ? "border-slate-400 bg-slate-100"
                    : "border-slate-500 bg-slate-900"
                }`}
              />
              <span className="truncate font-semibold text-slate-900 dark:text-slate-100">
                {bottomPlayerName}
              </span>
            </div>
            <span className="tabular-nums text-[11px] text-slate-600 dark:text-slate-400">
              Ply {boardPly} / {boardMaxPly}
            </span>
          </div>

          <BoardControls review={review} evaluation={evaluation} activeGame={activeGame} />

          {!isFullscreen && (
            <EvalGraph
              winPctSeries={activeGame?.win_pct_series ?? []}
              plies={activeGame?.plies ?? []}
              criticalMoments={activeGame?.critical_moments ?? []}
              currentPly={clampedPly}
              isAnalyzed={activeGame?.is_analyzed ?? false}
              isAnalyzing={analysisJob !== null}
              hideEval={isRecallLocked}
              onSelectPly={goToPly}
              onAnalyzeNow={analyze}
            />
          )}
        </div>
      </div>

      {/* Compact Fullscreen Coaching Summary Rail OR Full Right Coaching Column */}
      {isFullscreen ? (
        activeGame?.is_analyzed && (
          <aside className="hidden h-dvh w-[340px] shrink-0 flex-col overflow-y-auto border-l border-[var(--border-subtle)] bg-[var(--bg-panel)] xl:flex">
            {coach}
          </aside>
        )
      ) : (
        <aside className="flex w-full shrink-0 flex-col border-t border-[var(--border-subtle)] bg-[var(--bg-panel)] lg:h-full lg:w-[34%] lg:min-w-[310px] lg:overflow-hidden lg:border-l lg:border-t-0 xl:w-[370px] 2xl:w-[420px]">
          <div className="flex flex-col lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
            <MoveListPanel
              compact
              hideSpoilersForPly={
                isRecallLocked && activeCriticalMoment
                  ? activeCriticalMoment.ply
                  : null
              }
              game={activeGame}
              currentPly={clampedPly}
              isAnalyzing={analysisJob !== null}
              onSelectPly={goToPly}
              onAnalyzeGame={() => analyze?.()}
              onOpenLinkedAccounts={() => showSettings(true)}
              onOpenPastePgn={() => setPastePgnOpen(true)}
            />
            {coach}
          </div>
          <LocalEnginePanel
            fen={displayedPosition.fen}
            userElo={analysisElo}
            isRecallLocked={isRecallLocked}
            stockfishEnabled={localStockfishEnabled}
            onToggleStockfish={() => setLocalStockfishEnabled((v) => !v)}
            stockfishState={browserStockfish.state}
            stockfishTierId={browserStockfish.tierId}
            stockfishWarning={browserStockfish.warning}
            maiaEnabled={localMaiaEnabled}
            onToggleMaia={() => setLocalMaiaEnabled((v) => !v)}
            maiaState={browserMaia3.state}
            maiaTierId={browserMaia3.tierId}
            maiaWarning={browserMaia3.warning}
            maiaCalibrationStatus={maiaCalibration.status}
            maiaCalibrationProgress={maiaCalibration.progress}
            maiaCalibrationError={maiaCalibration.error}
            onAllowHeavyDownloads={() =>
              updateEnginePrefs({ allowHeavyDownloads: true })
            }
            onOpenSettings={() => showSettings()}
          />
          <WhatIfChat
            activeThread={activeWhatIfThread}
            hasActiveGame={activeGame !== null}
            isSubmitting={
              activeWhatIfThread !== null &&
              whatIfSubmittingKey === activeWhatIfThread.key
            }
            viewBoardState={whatIfViewState}
            onChangeViewBoardState={setWhatIfViewState}
            onDraftChange={handleWhatIfDraftChange}
            onSubmit={() => void handleSubmitWhatIf()}
            onCloseWhatIf={handleCloseWhatIf}
            variationPlayback={variationPlayback}
            onSelectVariationMove={handleSelectWhatIfVariation}
          />
        </aside>
      )}
    </div>
  );
}
