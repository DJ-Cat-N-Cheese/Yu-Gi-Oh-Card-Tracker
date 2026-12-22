import type { QueryClient } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { askAgainNow, isServerAway } from "../../api/connection";
import { ApiError } from "../../api/errors";
import { type Once, sendAttempt } from "../../data/change";
import { forgetUndo, setLastUndo } from "../../data/lastUndo";
import { refresh } from "../../data/refresh";
import { type Attempt, LEFT, NO_CONNECTION, type NotSaved, Tries } from "../../data/tries";
import { closeMessage, isOpen, say, sayInstead } from "../../ui/say";
import { type Deck, deckKey, deckName, type Place } from "./data";
import { type Cards, carry, sameCards } from "./deck";
import { isOwn, rememberOwn } from "./ownChanges";

/** Presses on the same card until this long after the last one are one step. */
const WAIT_MS = 350;
const KEPT_STEPS = 200;
const ELSEWHERE = "Also changed on another device";
const NOT_ANY_MORE = "Cannot be undone, the cards were changed since. See History.";
const NOT_REPEATED = "This cannot be repeated, the cards were changed since";

/** One thing somebody did to the cards. It is saved by itself, and Undo takes back exactly this. */
export interface Step {
  readonly from: Cards;
  readonly to: Cards;
  /** Steps with the same one, shortly after each other, are one. */
  readonly about: string;
}
interface Own extends Step {
  from: Cards;
  to: Cards;
  /** What the server takes it back with. Null: it does not know. */
  undoId?: string | null;
  undo: () => void;
}
/** A step that was taken back, for Redo. */
interface Undone {
  step: Own;
  /** What it did, in words. */
  text: string;
  /** The Undo itself, as the server calls it: taking that back makes the step again, for suggestions and the history too. */
  back?: string | undefined;
}
type Job = { save: Own; ready: number } | { undo: Undone } | { redo: Undone };
type Sent = { cards: Cards; revision: string } | { undoId: string };
interface Answer {
  deck?: Deck;
  /** What the server calls the undo that was just done. */
  operation?: string;
}
export type LastChange = NonNullable<Deck["last_change"]>;

export interface View {
  cards: Cards;
  /** Nothing can be changed until it is known what the server has. */
  locked: boolean;
  unsaved: boolean;
  busy: boolean;
  problem: NotSaved | undefined;
  canUndo: boolean;
  canRedo: boolean;
  /** Somebody else changed the deck so that a step from here does not fit any more. */
  conflict: boolean;
  /** Undo was pressed, but the last change came from elsewhere: somebody has to say yes first. */
  asking: { change: LastChange; text: string } | undefined;
}

const cardsOf = ({ main = [], extra = [], side = [] }: { [section in keyof Cards]?: Cards[section] | undefined }): Cards => ({ main, extra, side });

/**
 * The cards of a deck while it is edited. Every step shows at once and is sent a moment later, one after the other,
 * each with the revision it was made on. If another device was faster, the step is made on the cards of the server;
 * only if it does not fit there, somebody has to decide. The steps are sent also after the page was left.
 */
export class DeckSession {
  private saved: Cards;
  private revision: string;
  private jobs: Job[] = [];
  private steps: Own[] = [];
  private undone: Undone[] = [];
  /** The last change of the cards as the server knows it, whoever made it. */
  private last: LastChange | undefined;
  /** Changes from elsewhere that somebody decided to leave. */
  private readonly left = new Set<string>();
  private asking: LastChange | undefined;
  /** Says what a step did. The page knows the names of the cards. */
  private words: (from: Cards, to: Cards) => string = () => "the last change";
  readonly sayWith = (words: (from: Cards, to: Cards) => string): void => {
    this.words = words;
  };
  private readonly tries = new Tries<Sent, (sent: Sent, once: Once) => Promise<Answer>>();
  private attempt: Attempt<Sent, (sent: Sent, once: Once) => Promise<Answer>> | undefined;
  private problem: NotSaved | undefined;
  /** What was refused, for "Try again". */
  private refused: Job[] = [];
  private running = false;
  private conflict = false;
  private open = false;
  /** The server is changing the cards for this page; until its answer is here, the new cards are nobody else's. */
  private held = false;
  /** One at a time, about the newest step that has something to say. */
  private message: { id: number; step: Own } | undefined;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private view: View;
  private readonly listeners = new Set<() => void>();

  private readonly client: QueryClient;
  private readonly place: Place;

  constructor(client: QueryClient, place: Place, deck: Deck) {
    this.client = client;
    this.place = place;
    this.saved = cardsOf(deck);
    this.revision = deck.revision;
    this.last = lastOf(deck);
    this.view = this.look();
  }

  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  readonly get = () => this.view;

  /** The page is there, or it was left: then nothing waits any longer. */
  readonly attach = () => {
    this.open = true;
    return () => {
      this.open = false;
      void this.work();
    };
  };

  private look(): View {
    let cards = this.saved;
    for (const job of this.jobs) {
      if ("save" in job) cards = carry(cards, job.save.from, job.save.to) ?? job.save.to;
      else if ("undo" in job) cards = carry(cards, job.undo.step.to, job.undo.step.from, true) ?? cards;
      else cards = carry(cards, job.redo.step.from, job.redo.step.to) ?? cards;
    }
    const unknown = this.problem?.saved === "unknown";
    return {
      cards, locked: unknown || this.conflict, unsaved: this.jobs.length > 0, busy: this.running, problem: this.problem,
      canUndo: this.steps.length > 0 || this.other() !== undefined, canRedo: this.undone.length > 0, conflict: this.conflict,
      asking: this.asking && { change: this.asking, text: this.words(cardsOf(this.asking.before), this.saved) },
    };
  }
  /** The last change, if it is none of the steps made here. */
  private other(): LastChange | undefined {
    const { last } = this;
    return !last || this.jobs.length > 0 || this.steps.some(({ undoId }) => undoId === last.undo_id) ? undefined : last;
  }
  private changed(): void {
    if (this.asking && this.asking.undo_id !== this.other()?.undo_id) this.asking = undefined;
    this.view = this.look();
    this.listeners.forEach((listener) => listener());
  }

  // ------------------------------------------------------------------------------------------------ what a person does

  /** Undefined: nothing changed. */
  step(to: Cards, about: string): Step | undefined {
    const now = this.view.cards;
    if (this.view.locked || sameCards(now, to)) return undefined;
    for (const { step } of this.undone) this.hush(step);
    this.undone = [];
    this.forgetProblem();
    const last = this.jobs.at(-1);
    let step: Own;
    if (last && "save" in last && last.save.about === about && !(this.running && this.jobs.length === 1)) {
      step = last.save;
      step.to = to;
      last.ready = Date.now() + WAIT_MS;
      if (sameCards(step.from, to)) {
        this.drop(step);
        this.changed();
        return undefined;
      }
    } else step = this.push(now, to, about);
    this.changed();
    void this.work();
    return step;
  }

  private push(from: Cards, to: Cards, about: string): Own {
    const step: Own = { from, to, about, undo: () => this.takeBack(step) };
    this.steps = [...this.steps, step].slice(-KEPT_STEPS);
    this.jobs.push({ save: step, ready: Date.now() + WAIT_MS });
    setLastUndo(step.undo);
    return step;
  }

  /** Before the server is asked to change the cards. Afterwards comes `adopt`, or `release` if it did not. */
  readonly hold = (): void => {
    this.held = true;
  };
  readonly release = (): void => {
    this.held = false;
    const loaded = this.client.getQueryData<Deck>(deckKey(this.place));
    if (loaded) this.receive(loaded);
  };

  /** The server changed the cards for somebody on this page, such as a suggestion. It is a step like any other. */
  readonly adopt = (deck: Deck, text: string): void => {
    this.held = false;
    const undoId = deck.last_change?.undo_id;
    if (undoId) rememberOwn(undoId);
    const step: Own = { from: this.saved, to: cardsOf(deck), about: "", undoId: undoId ?? null, undo: () => this.takeBack(step) };
    const isNew = !!undoId && !sameCards(step.from, step.to);
    [this.saved, this.revision, this.undone, this.last] = [step.to, deck.revision, [], lastOf(deck)];
    this.client.setQueryData<Deck>(deckKey(this.place), deck);
    if (isNew) {
      this.steps = [...this.steps, step].slice(-KEPT_STEPS);
      setLastUndo(step.undo);
      this.tell(step, text);
    } else say(text);
    this.changed();
  };

  /** The server took a step back for somebody on this page. `operation` is what it calls that. */
  readonly adoptBack = (deck: Deck, operation: string | null | undefined): void => {
    this.held = false;
    const newest = this.steps.at(-1);
    const step: Own = newest && sameCards(newest.to, this.saved) ? newest : { from: cardsOf(deck), to: this.saved, about: "", undo: () => this.takeBack(step) };
    this.steps = this.steps.filter((one) => one !== step);
    forgetUndo(step.undo);
    [this.saved, this.revision, this.last] = [cardsOf(deck), deck.revision, lastOf(deck)];
    this.client.setQueryData<Deck>(deckKey(this.place), deck);
    this.isBack({ step, text: this.words(step.from, step.to), back: operation ?? undefined });
    this.changed();
  };

  /** The message about a step. It goes when the step is taken back another way. */
  readonly tell = (step: Step, text: string): void => {
    const own = step as Own;
    const old = this.message?.id;
    if (old !== undefined && isOpen(old)) sayInstead(old, text, own.undo);
    this.message = { id: old !== undefined && isOpen(old) ? old : say(text, { undo: own.undo }), step: own };
  };
  /** From now on it can be made again. */
  private isBack(undone: Undone): void {
    this.undone.push(undone);
    if (this.message) closeMessage(this.message.id);
    this.message = { id: say(`Taken back: ${undone.text}`, { action: { label: "Redo", run: () => this.makeAgain(undone) } }), step: undone.step };
  }
  private hush(step: Own): void {
    if (this.message?.step !== step) return;
    closeMessage(this.message.id);
    this.message = undefined;
  }

  readonly undo = (): void => {
    if (this.view.locked) return;
    const other = this.other();
    const step = this.steps.at(-1);
    if (!other || (step && this.left.has(other.undo_id))) step?.undo();
    else if (isOwn(other.undo_id)) this.takeOther(other);
    else {
      this.asking = other;
      this.changed();
    }
  };
  /** The two answers to `asking`. */
  readonly takeAsked = (): void => {
    const { asking } = this;
    this.asking = undefined;
    if (asking && !this.view.locked) this.takeOther(asking);
    else this.changed();
  };
  readonly leaveAsked = (): void => {
    if (this.asking) this.left.add(this.asking.undo_id);
    this.asking = undefined;
    this.changed();
  };
  private takeOther({ undo_id: undoId, before }: LastChange): void {
    const step: Own = { from: cardsOf(before), to: this.saved, about: "", undoId, undo: () => this.takeBack(step) };
    this.steps = [...this.steps, step];
    this.takeBack(step);
  }

  private takeBack(step: Own): void {
    if (this.view.locked) return;
    if (!this.steps.includes(step)) return void say(NOT_ANY_MORE, { bad: true });
    const last = this.jobs.at(-1);
    this.steps = this.steps.filter((one) => one !== step);
    forgetUndo(step.undo);
    const undone: Undone = { step, text: this.words(step.from, step.to) };
    this.isBack(undone);
    const before = this.steps.at(-1);
    if (before) setLastUndo(before.undo);
    if (last && "save" in last && last.save === step && !(this.running && this.jobs.length === 1)) {
      this.jobs.pop(); // it was never sent
      this.changed();
      return;
    }
    this.jobs.push({ undo: undone });
    this.changed();
    void this.work();
  }
  private drop(step: Own): void {
    this.jobs = this.jobs.filter((job) => !("save" in job && job.save === step));
    this.steps = this.steps.filter((one) => one !== step);
    this.hush(step);
    forgetUndo(step.undo);
  }

  readonly redo = (): void => {
    const undone = this.undone.at(-1);
    if (undone) this.makeAgain(undone);
  };
  private makeAgain(undone: Undone): void {
    if (this.view.locked) return;
    if (!this.undone.includes(undone)) return void say(NOT_REPEATED, { bad: true });
    this.forgetProblem();
    this.undone = this.undone.filter((one) => one !== undone);
    this.steps = [...this.steps, undone.step].slice(-KEPT_STEPS);
    this.jobs.push({ redo: undone });
    setLastUndo(undone.step.undo);
    this.tell(undone.step, `Done again: ${undone.text}`);
    this.changed();
    void this.work();
  }
  /** It was not done after all. */
  private cancel(job: Job): void {
    if ("save" in job) return this.drop(job.save);
    const undone = "undo" in job ? job.undo : job.redo;
    this.hush(undone.step);
    if ("undo" in job) {
      this.undone = this.undone.filter((one) => one !== undone);
      this.steps = [...this.steps, undone.step];
      setLastUndo(undone.step.undo);
    } else {
      this.steps = this.steps.filter((one) => one !== undone.step);
      forgetUndo(undone.step.undo);
      this.undone.push(undone);
    }
  }

  // ------------------------------------------------------------------------------------------------ what the server says

  /** The deck was loaded again. */
  receive(deck: Deck): void {
    if (this.running || this.held || deck.revision === this.revision) return;
    const incoming = cardsOf(deck);
    if (this.problem?.saved === "unknown" && this.attempt) {
      const { input } = this.attempt;
      if ("cards" in input && sameCards(input.cards, incoming)) this.settle(deck); // the answer was lost, but it was saved
      return;
    }
    if (this.conflict) {
      [this.saved, this.revision] = [incoming, deck.revision];
      this.changed();
      return;
    }
    const isSame = sameCards(incoming, this.saved);
    [this.saved, this.revision] = [incoming, deck.revision];
    this.last = lastOf(deck);
    if (!isSame) say(this.jobs.length > 0 ? ELSEWHERE : "This deck was changed on another device");
    this.changed();
  }

  private async work(): Promise<void> {
    clearTimeout(this.timer);
    if (this.running || this.conflict || this.problem?.saved === "unknown") return;
    const job = this.jobs[0];
    if (!job) return;
    if ("save" in job && this.open && this.jobs.length === 1) {
      const wait = job.ready - Date.now();
      if (wait > 0) {
        this.timer = setTimeout(() => void this.work(), wait);
        return;
      }
    }
    const sent = this.next(job);
    if (sent === undefined) {
      this.conflict = true;
      if (!this.open) {
        say(`${deckName(this.place.filename)} was changed on another device. Your last change was not saved.`, { bad: true });
        this.jobs = [];
      }
      return this.changed();
    }
    if (sent === null) {
      this.jobs.shift();
      this.changed();
      return this.work();
    }
    await this.send(sent);
  }

  /** What to send for a job. Undefined: it does not fit any more. Null: there is nothing to send. */
  private next(job: Job): Sent | undefined | null {
    if ("undo" in job) return job.undo.step.undoId ? { undoId: job.undo.step.undoId } : null;
    if ("redo" in job) {
      const { step, back } = job.redo;
      if (back) return { undoId: back };
      const again = carry(this.saved, step.from, step.to); // it never reached the server, or nobody knows what the undo was called
      if (again && !sameCards(this.saved, again)) return { cards: again, revision: this.revision };
      say(NOT_REPEATED, { bad: true });
      this.cancel(job);
      this.undone = this.undone.filter((one) => one !== job.redo);
      return null;
    }
    const cards = carry(this.saved, job.save.from, job.save.to);
    if (cards === undefined) return undefined;
    [job.save.from, job.save.to] = [this.saved, cards];
    return { cards, revision: this.revision };
  }

  private async send(input: Sent): Promise<void> {
    if (isServerAway() && !this.tries.isOpen(input)) {
      askAgainNow(); // it may be back, and the next press then works
      return this.failed(NO_CONNECTION);
    }
    this.running = true;
    this.attempt = this.tries.attempt(input, (sent, once) => this.request(sent, once));
    this.changed();
    let answer: Answer = {};
    try {
      answer = (await sendAttempt(this.attempt)) ?? {};
    } catch (error) {
      this.running = false;
      if (error instanceof ApiError && error.code === "revision_changed" && "cards" in input) {
        this.tries.settle(input);
        const current = error.current as Deck | null | undefined;
        if (!current) return this.gone();
        [this.saved, this.revision] = [cardsOf(current), current.revision];
        this.last = lastOf(current);
        const [job] = this.jobs;
        if (job && (!("save" in job) || this.next(job) !== undefined)) say(ELSEWHERE);
        this.changed();
        return this.work();
      }
      if ("undoId" in input && error instanceof ApiError && ["conflict", "not_found"].includes(error.code)) {
        this.tries.settle(input);
        const job = this.jobs.shift();
        if (job) this.cancel(job);
        if (job && "undo" in job) this.steps = this.steps.filter((one) => one !== job.undo.step); // it never can be
        if (job && "redo" in job) this.undone = this.undone.filter((one) => one !== job.redo);
        say(job && "redo" in job ? NOT_REPEATED : NOT_ANY_MORE, { bad: true });
        this.changed();
        return this.work();
      }
      if (!("undoId" in input && error instanceof ApiError && error.code === "already_undone")) return void this.failed(this.tries.failed(this.attempt, error));
    }
    await this.done(input, answer);
    return this.work();
  }

  /** Somebody deleted, moved or renamed the deck. There is nothing left to save to. */
  private gone(): void {
    for (const job of this.jobs) this.cancel(job);
    this.jobs = [];
    say(`${deckName(this.place.filename)} was deleted, moved or renamed elsewhere. Your last change was not saved.`, { bad: true });
    this.changed();
    void refresh(this.client, ["decks"]);
  }

  private async request(sent: Sent, once: Once): Promise<Answer> {
    const at = { path: { filename: this.place.filename }, query: { folder: this.place.folder } };
    if ("cards" in sent) {
      const deck = await take(api.PUT("/api/v1/decks/{filename}", {
        params: at,
        body: { main: [...sent.cards.main], extra: [...sent.cards.extra], side: [...sent.cards.side] },
        headers: { ...once, "If-Match": `"${sent.revision}"` },
      }));
      return deck ? { deck } : {};
    }
    const done = await take(api.POST("/api/v1/undo", { body: { operation_id: sent.undoId }, headers: once }));
    return done?.operation_id ? { operation: done.operation_id } : {};
  }

  /** The first job is done. Without an answer the deck is asked for. */
  private async done(input: Sent, answer: Answer): Promise<void> {
    this.tries.settle(input);
    this.forgetProblem();
    this.running = true; // until the page has the answer, as an older one must not look like a change of somebody else
    let { deck } = answer;
    if (!deck) {
      const at = { path: { filename: this.place.filename }, query: { folder: this.place.folder } };
      deck = await take(api.GET("/api/v1/decks/{filename}", { params: at })).catch(() => undefined); // it may have another name by now
    }
    const job = this.jobs.shift();
    if (job && "undo" in job) job.undo.back = answer.operation;
    else if (job) {
      const step = "save" in job ? job.save : job.redo.step;
      if ("cards" in input) {
        if ("redo" in job) [step.from, step.to] = [this.saved, input.cards];
        this.saved = input.cards;
        step.undoId = undefined;
      }
      step.undoId ??= deck?.undo_id ?? deck?.last_change?.undo_id ?? null;
      if (step.undoId) rememberOwn(step.undoId);
      else this.steps = this.steps.filter((one) => one !== step);
    }
    if (deck) {
      [this.saved, this.revision, this.last] = [cardsOf(deck), deck.revision, lastOf(deck)];
      const key = deckKey(this.place);
      await this.client.cancelQueries({ queryKey: key });
      this.client.setQueryData<Deck>(key, deck);
    }
    this.running = false;
    void refresh(this.client, ["decks"]);
    this.changed();
  }

  private failed(problem: NotSaved): void {
    this.running = false;
    this.problem = problem;
    if (problem.saved === "no") {
      // Back to what the server has.
      this.refused = this.jobs;
      this.jobs = [];
      for (const job of this.refused.toReversed()) this.cancel(job);
    }
    if (!this.open) say(problem.saved === "unknown" ? LEFT : problem.text, { bad: true }); // the page was left
    this.changed();
    if (problem.saved === "unknown") void refresh(this.client, ["decks"]);
  }
  private forgetProblem(): void {
    this.problem = undefined;
    this.refused = [];
  }

  /** Sends the same again. It is never done twice, unless somebody looked. */
  readonly again = (): void => {
    if (this.running || !this.problem) return;
    if (this.problem.look && this.attempt) this.tries.settle(this.attempt.input);
    const unknown = this.problem.saved === "unknown";
    const { refused } = this;
    this.problem = undefined;
    this.refused = [];
    if (unknown && this.attempt) {
      this.changed();
      void this.send(this.attempt.input);
      return;
    }
    for (const job of refused) {
      if ("save" in job) this.steps.push(job.save);
      else if ("undo" in job) {
        this.steps = this.steps.filter((one) => one !== job.undo.step);
        this.undone.push(job.undo);
      } else {
        this.undone = this.undone.filter((one) => one !== job.redo);
        this.steps.push(job.redo.step);
      }
    }
    this.jobs = [...refused, ...this.jobs];
    this.changed();
    void this.work();
  };

  /** Somebody has looked, or the deck shows it: it is saved. */
  readonly settle = (deck?: Deck): void => {
    if (this.running || !this.attempt) return;
    this.problem = undefined;
    void this.done(this.attempt.input, deck ? { deck } : {}).then(() => this.work());
  };

  readonly dismiss = (): void => {
    this.forgetProblem();
    this.changed();
  };

  /** The cards of the server stay; what does not fit is given up. */
  readonly takeTheirs = (): void => {
    for (const job of this.jobs) this.cancel(job);
    this.jobs = [];
    this.conflict = false;
    this.changed();
  };
  readonly keepMine = (): void => {
    const mine = this.view.cards;
    for (const job of this.jobs) this.cancel(job);
    this.jobs = [];
    this.conflict = false;
    if (!sameCards(mine, this.saved)) this.push(this.saved, mine, "keep");
    this.changed();
    void this.work();
  };
}

const lastOf = ({ last_change: last }: Deck): LastChange | undefined => (last && !last.reason ? last : undefined);
