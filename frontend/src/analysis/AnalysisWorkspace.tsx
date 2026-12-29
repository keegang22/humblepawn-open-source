/** Main analysis tab layout wiring board review, eval bar/graph, move list, coach card, local engines, and What-If chat. */
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { MoveDiagonal2, RotateCcw } from "lucide-react";
import { fetchEngineAnalysisStatus } from "../api/client";
import { ChessBoardView } from "../components/ChessBoardView";
import { CoachSidebar } from "../components/CoachSidebar";
import { EvalBar } from "../components/EvalBar";
import { EvalGraph } from "../components/EvalGraph";
import { EngineDownloadBanner } from "../components/EngineDownloadBanner";
import { LocalEnginePanel } from "../components/LocalEnginePanel";
import { MoveListPanel, ScratchpadMoveList } from "../components/MoveListPanel";
import { WhatIfChat } from "../components/WhatIfChat";
import { ANALYZE_ACTION_LABEL } from "../config/brand";
import type { Account } from "../workspace/useAccount";
import type { GameAnalysis } from "../workspace/useGameAnalysis";
import type { WorkspaceControls } from "../workspace/useWorkspace";
import { BoardControls, BoardHeader } from "./BoardControls";
import { EngineEvidenceDetails, useEngineEvidence } from "./engineEvidence";
import { useBoardSize } from "./useBoardSize";
import { useBoardKeys } from "./useBoardKeys";
import { useEvaluation } from "./useEvaluation";
import { useMaiaCalibration, type MaiaCalibrationProviders } from "./useMaiaCalibration";
import { useReview } from "./useReview";

const studyTabs = ["Coach", "Engines", "Moves"] as const;
type StudyTab = (typeof studyTabs)[number];

export function AnalysisWorkspace({ game, controls, account }: {
  game: GameAnalysis;
  controls: WorkspaceControls;
  account: Account;
}) {
  const { activeGame, analysisJob, runAnalysisStream } = game;
  const { isFullscreen, showSettings, setPastePgnOpen } = controls;
  const studyId = useId();
  const studyTabRefs = useRef<Partial<Record<StudyTab, HTMLButtonElement | null>>>({});
  const gameId = activeGame?.game_id ?? null;
  const [engineAnalysisEnabled, setEngineAnalysisEnabled] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    void fetchEngineAnalysisStatus(controller.signal).then(({ enabled }) => {
      if (!controller.signal.aborted) setEngineAnalysisEnabled(enabled);
    }).catch(() => {
      if (!controller.signal.aborted) setEngineAnalysisEnabled(false);
    });
    return () => controller.abort();
  }, []);
  const awaitingAnalysis = activeGame !== null && !activeGame.is_analyzed;
  const [studySelection, setStudySelection] = useState<{ gameId: typeof gameId; tab: StudyTab } | null>(null);
  const studyTab = studySelection?.gameId === gameId
    ? studySelection.tab
    : awaitingAnalysis ? "Moves" : "Coach";

  function selectStudyTab(tab: StudyTab) {
    setStudySelection({ gameId, tab });
  }

  function handleStudyKeys(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    let nextIndex: number;
    switch (event.key) {
      case "ArrowLeft": nextIndex = (index + studyTabs.length - 1) % studyTabs.length; break;
      case "ArrowRight": nextIndex = (index + 1) % studyTabs.length; break;
      case "Home": nextIndex = 0; break;
      case "End": nextIndex = studyTabs.length - 1; break;
      case "f": case "F": event.stopPropagation(); return;
      default: return;
    }
    event.preventDefault();
    event.stopPropagation();
    const nextTab = studyTabs[nextIndex];
    selectStudyTab(nextTab);
    studyTabRefs.current[nextTab]?.focus();
  }

  const maiaProvidersRef = useRef<MaiaCalibrationProviders | null>(null);
  const review = useReview(game, account, controls, maiaProvidersRef);
  useBoardKeys(review, controls);
  const evaluation = useEvaluation(
    review, activeGame, account.settings?.user_elo ?? 1500, controls.activeTab === "analysis",
  );
  const {
    activeCriticalMoment, activeRecallMode, isRecallLocked, recallNote, setRecallNote,
    handleRevealRecall, activeRecallAttempt, recallViewState, setRecallViewState,
    handleAskWhatIfForCandidate, isExplaining, explainError, ordinaryCoaching, handleExplainMove, goToPly,
    variationPlayback, handleSelectCoachingVariation, activeWhatIfThread, handleCloseWhatIf,
    explorePosition, clearExploration, exploreLastSan, displayedPosition,
    scratchpadMoves, goToBoardPly,
    handleUserMove, clampedPly, boardPly, boardMaxPly, orientation, whatIfSubmittingKey, whatIfViewState,
    setWhatIfViewState, handleWhatIfDraftChange, handleSubmitWhatIf, handleSelectWhatIfVariation,
  } = review;
  const engineMove = engineAnalysisEnabled && !isRecallLocked && !variationPlayback && !explorePosition
    ? activeGame?.plies.find(({ ply }) => ply === clampedPly) : undefined;
  const engine = useEngineEvidence(gameId, engineMove);
  const board = useBoardSize(isFullscreen);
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
      ordinaryCoaching={ordinaryCoaching}
      onExplainMove={(ply, force) =>
        void handleExplainMove(ply, force)
      }
      onSelectPly={goToPly}
      variationPlayback={variationPlayback}
      onSelectVariationMove={handleSelectCoachingVariation}
      engine={engine}
    />
  );
  const analyze = activeGame ? () => {
    if (analysisJob !== null) return;
    void runAnalysisStream(
      activeGame.game_id, `${activeGame.white} vs ${activeGame.black}`, Boolean(activeGame.is_ephemeral),
    );
  } : undefined;
  const scratchpad = scratchpadMoves.length > 0 ? (
    <ScratchpadMoveList moves={scratchpadMoves} currentPly={boardPly} onSelectPly={goToBoardPly} />
  ) : null;
  const moveList = (
    <MoveListPanel
      hideSpoilersForPly={isRecallLocked && activeCriticalMoment ? activeCriticalMoment.ply : null}
      game={activeGame}
      currentPly={clampedPly}
      isAnalyzing={analysisJob !== null}
      onSelectPly={goToPly}
      onAnalyzeGame={() => analyze?.()}
      onOpenLinkedAccounts={() => showSettings(true)}
      onOpenPastePgn={() => setPastePgnOpen(true)}
    />
  );

  return (
    <div className={`mx-auto flex min-h-0 w-full min-w-0 flex-1 flex-col overflow-y-auto lg:flex-row lg:overflow-hidden ${
      isFullscreen ? "" : "max-w-[1160px]"
    }`}>
      {/* Center Board Column */}
      <div
        ref={board.columnRef}
        className={`flex min-w-0 shrink-0 flex-col items-center ${
          isFullscreen
            ? "h-dvh flex-1 overflow-y-auto p-3"
            : "p-2 lg:min-h-0 lg:flex-1 lg:overflow-y-auto"
        }`}
      >
        <div
          ref={board.contentRef}
          className={`flex w-full max-w-full shrink-0 flex-col gap-1.5 ${isFullscreen ? "my-auto" : ""}`}
          style={board.size === null ? undefined : { width: Math.max(560, board.size + 60) }}
        >
          <EngineDownloadBanner />

          {/* Top Player Bar */}
          <BoardHeader review={review} controls={controls}>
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
                <span className="shrink-0 rounded-full border border-amber-400 bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300">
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
                className="inline-flex min-h-6 items-center gap-1 rounded-full border border-line-strong bg-elevated px-2.5 py-0.5 text-xs font-medium text-ink hover:bg-interactive focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus"
              >
                <RotateCcw className="h-3 w-3" />
                {activeGame ? `Exploring ${exploreLastSan ?? ""} · Reset` : "Reset"}
              </button>
            ) : null}
          </BoardHeader>

          {/* Eval Bar + Board */}
          <div ref={board.boardRef} className="flex items-stretch justify-center gap-2">
            <EvalBar
              winPctWhite={evalBarWinPctWhite}
              orientation={orientation}
              hidden={isRecallLocked}
              source={evalBarSource}
            />
            <div className="relative min-w-0" style={{ width: board.size ?? "100%" }}>
              <ChessBoardView
                fen={displayedPosition.fen}
                orientation={orientation}
                turnColor={displayedPosition.turn}
                lastMove={displayedPosition.lastMove}
                check={displayedPosition.check}
                legalDests={displayedPosition.legalDests}
                autoShapes={semanticArrows}
                onUserMove={handleUserMove}
                fitContainer
              />
              <button
                type="button"
                {...board.handleProps}
                aria-label="Resize board"
                title="Drag to resize the board. Double-click to fit the window."
                className="absolute -right-4 -bottom-1 z-10 inline-flex size-4 cursor-nwse-resize touch-none items-center justify-center rounded border border-line-strong bg-elevated text-ink-secondary hover:bg-interactive hover:text-ink"
              >
                <MoveDiagonal2 className="size-3" aria-hidden="true" />
              </button>
            </div>
          </div>

          {/* Bottom Player Bar */}
          <div ref={board.lastRowRef} className="flex items-center justify-between px-1 text-xs sm:pl-10">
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

      <aside aria-label="Study panel" className={isFullscreen
        ? `hidden h-dvh w-[340px] shrink-0 flex-col border-l border-line bg-surface ${activeGame?.is_analyzed ? "xl:flex" : ""}`
        : "flex w-full shrink-0 flex-col border-t border-line bg-surface lg:w-[380px] lg:border-l lg:border-t-0"}>
        <div hidden={isFullscreen}>
          <div role="tablist" aria-label="Study panels" className="flex gap-1 border-b border-line bg-elevated p-2">
            {studyTabs.map((tab, index) => (
              <button
                key={tab}
                ref={(element) => { studyTabRefs.current[tab] = element; }}
                type="button"
                role="tab"
                id={`${studyId}-${tab}-tab`}
                aria-selected={studyTab === tab}
                aria-controls={`${studyId}-${tab}-panel`}
                tabIndex={studyTab === tab ? 0 : -1}
                onClick={() => selectStudyTab(tab)}
                onKeyDown={(event) => handleStudyKeys(event, index)}
                className="min-h-10 min-w-0 flex-1 rounded-lg border border-transparent px-2 text-sm font-semibold text-ink-secondary hover:bg-interactive aria-selected:border-line-strong aria-selected:bg-surface aria-selected:text-ink"
              >
                {tab}
              </button>
            ))}
          </div>
        </div>
        <div className="min-h-0 lg:flex-1 lg:overflow-y-auto">
          <div role={isFullscreen ? undefined : "tabpanel"} id={`${studyId}-Coach-panel`}
            aria-labelledby={isFullscreen ? undefined : `${studyId}-Coach-tab`}
            hidden={!isFullscreen && studyTab !== "Coach"} tabIndex={isFullscreen ? undefined : 0}>
            {!activeGame && (scratchpad ?? moveList)}
            {coach}
            {awaitingAnalysis && engine && (
              <section aria-label="Verified move analysis" className="mx-3 my-3 space-y-3 rounded-xl border border-line bg-elevated p-3 text-ink">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-sm font-semibold">{engine.san}</h2>
                  {!engine.result && (
                    <button type="button" onClick={engine.run} disabled={engine.pending}
                      className="min-h-9 rounded-lg bg-blue-700 px-3 text-sm font-semibold text-white hover:bg-blue-800 disabled:opacity-55 dark:bg-blue-600 dark:hover:bg-blue-500">
                      {engine.pending ? "Analyzing…" : "Analyze with AI"}
                    </button>
                  )}
                </div>
                <EngineEvidenceDetails engine={engine} />
              </section>
            )}
            {awaitingAnalysis && (
              <div className="space-y-3 p-4 text-sm text-ink-secondary">
                <p>Analyze with Stockfish 19 to find key moments, or open the Moves tab to step through the game.</p>
                <button type="button" onClick={analyze} disabled={analysisJob !== null}
                  className="min-h-10 rounded-lg bg-success px-3 font-semibold text-success-ink disabled:opacity-50">
                  {analysisJob ? "Analyzing..." : ANALYZE_ACTION_LABEL}
                </button>
              </div>
            )}
          </div>
          <div role="tabpanel" id={`${studyId}-Engines-panel`} aria-labelledby={`${studyId}-Engines-tab`}
            hidden={isFullscreen || studyTab !== "Engines"} tabIndex={0}>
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
          </div>
          <div role="tabpanel" id={`${studyId}-Moves-panel`} aria-labelledby={`${studyId}-Moves-tab`}
            hidden={isFullscreen || studyTab !== "Moves"} tabIndex={0}>
            {activeGame ? moveList : scratchpad ?? <p className="p-4 text-sm text-ink-secondary">No game loaded.</p>}
          </div>
        </div>
        <div hidden={isFullscreen} className="shrink-0">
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
        </div>
      </aside>
    </div>
  );
}
