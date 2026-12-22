import { type ReactNode, useEffect, useRef, useState } from "react";

import { longDate } from "../data/money";
import { amountIn, dateIn, type Reading } from "../data/reading";
import { anySetCodeIn, type KnownCodes, setCodeIn } from "../data/setCodes";
import { Button, IconButton } from "./Button";
import { Field, type InputProps } from "./FieldFrame";

const WAIT_MS = 600;

/** Types into a field for somebody, so that its page hears of it like of a key. */
function typeInto(input: HTMLInputElement, text: string): void {
  if (input.value === text) return;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, text);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

const isPlainButton = (target: EventTarget | null) => target instanceof Element && target.closest("button:not([aria-haspopup]):not([role])") !== null;

interface ReadFieldProps<Value> extends InputProps {
  read: (text: string) => Reading<Value>;
  /** If it cannot be read. */
  wrong: string;
  before?: ReactNode;
  after?: ReactNode;
}

/**
 * A field that reads what people type. The value stays the text; the line below says what was understood, asks if two
 * answers are possible, or says what is wrong: on leaving, or 600 ms after the last key if it can no longer
 * become right. On leaving, the understood value replaces the text.
 */
function ReadField<Value>({ label, hint, error, read, wrong, before, after, ...input }: ReadFieldProps<Value>) {
  const field = useRef<HTMLInputElement>(null);
  const [inner, setInner] = useState(String(input.defaultValue ?? ""));
  const text = input.value === undefined ? inner : String(input.value);
  const reading = read(text);
  /** Whether what is wrong shows already. */
  const [strict, setStrict] = useState(false);
  /** What was typed by hand last. The line about it stays when the field is left, so that nothing moves. */
  const [typed, setTyped] = useState("");
  const isOwn = useRef(false);
  const put = (next: string) => {
    isOwn.current = true;
    typeInto(field.current!, next);
    isOwn.current = false;
  };

  const isWrong = reading.is === "wrong";
  useEffect(() => {
    if (!isWrong || typed === "") return;
    const timer = setTimeout(() => setStrict(true), WAIT_MS);
    return () => clearTimeout(timer);
  }, [isWrong, typed]);

  // A press on a button keeps the focus here until the click is done: nothing may move under the finger.
  const [focused, setFocused] = useState(false);
  useEffect(() => {
    if (!focused) return;
    const keep = (event: MouseEvent) => {
      if (event.button === 0 && isPlainButton(event.target)) event.preventDefault();
    };
    document.addEventListener("mousedown", keep);
    return () => document.removeEventListener("mousedown", keep);
  }, [focused]);

  const asks = reading.is === "ask";
  const ownError = strict && (isWrong || reading.is === "open") ? ((reading.is === "wrong" && reading.why) || wrong) : undefined;
  let answer: ReactNode;
  if (reading.is === "ask") {
    answer = (
      <span className="field-ask">
        {reading.question}
        {reading.choices.map((choice) => (
          <Button
            key={choice.text}
            small
            onClick={() => {
              setTyped("");
              put(choice.text);
              field.current?.focus();
            }}
          >
            {choice.label}
          </Button>
        ))}
      </span>
    );
  } else if (reading.is === "read" && typed !== "" && typed.trim() !== reading.words) answer = `= ${reading.words}`;

  return (
    <Field label={label} hint={hint} error={asks ? undefined : (ownError ?? error)} answer={answer}>
      {(control) => (
        <>
          {before}
          <input
            type="text"
            autoComplete="off"
            spellCheck={false}
            {...input}
            {...control}
            aria-invalid={control["aria-invalid"] ?? (asks && error ? true : undefined)}
            ref={field}
            onChange={(event) => {
              setInner(event.target.value);
              if (!isOwn.current) setTyped(event.target.value);
              if (read(event.target.value).is === "read") setStrict(false);
              input.onChange?.(event);
            }}
            onFocus={(event) => {
              setFocused(true);
              input.onFocus?.(event);
            }}
            onBlur={(event) => {
              setFocused(false);
              setStrict(isWrong || reading.is === "open");
              if (reading.is === "read") put(reading.text);
              input.onBlur?.(event);
            }}
          />
          {after}
        </>
      )}
    </Field>
  );
}

/**
 * An amount of money: `12,5`, `€ 12.50` and `1.234,56` are understood, `1.000` is asked. The value stays the text;
 * `readAmount` gives the cents, or null as long as there is no certain amount.
 */
export function AmountField({ currency = "€", ...input }: InputProps & { currency?: string }) {
  return <ReadField inputMode="decimal" {...input} read={(text) => amountIn(text, currency)} wrong="Enter an amount, for example 12.50" before={<span aria-hidden="true">{currency}</span>} />;
}

/**
 * A day: `22.12.2026`, `22.12.`, `22 Dec 2026` or from the calendar. The value stays the text; `readDate` gives
 * `2026-12-22`, or null. `past`: for purchases and sales, which are never in the future.
 */
export function DateField({ past = false, ...input }: Omit<InputProps, "type"> & { past?: boolean }) {
  const native = useRef<HTMLInputElement>(null);
  return (
    <ReadField
      {...input}
      read={(text) => dateIn(text, { past })}
      wrong="Enter a date, for example 22.12.2026"
      after={
        <>
          <input ref={native} className="date-native" type="date" tabIndex={-1} aria-hidden="true" onChange={(event) => takeDay(event.target)} />
          <IconButton icon="calendar" label="Open the calendar" disabled={input.disabled} onClick={() => openCalendar(native.current!)} />
        </>
      }
    />
  );
}

function takeDay(native: HTMLInputElement): void {
  const text = native.closest(".input")?.querySelector<HTMLInputElement>("input:not(.date-native)");
  if (!text || !native.value) return;
  typeInto(text, longDate(native.value));
  text.focus();
}

function openCalendar(native: HTMLInputElement): void {
  try {
    native.showPicker();
  } catch {
    native.focus(); // an older browser opens it on its own
    native.click();
  }
}

/** A set code as printed or typed in a hurry; the catalog decides. `known` comes from `knownCodes`. `mayLack`: also a printing the catalog does not have. */
export function SetCodeField({ known, mayLack = false, ...input }: InputProps & { known: KnownCodes; mayLack?: boolean }) {
  return <ReadField autoCapitalize="characters" {...input} read={(text) => (mayLack ? anySetCodeIn : setCodeIn)(text, known)} wrong="Enter a set code, for example LOB-EN001" />;
}
