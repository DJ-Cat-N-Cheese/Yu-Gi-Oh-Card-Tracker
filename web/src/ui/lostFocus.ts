let left: HTMLElement | undefined;

/** The control that had the focus when it was locked. `NotSavedNote` takes the focus over, and gives it back. */
export const lostFocus = {
  leave(control: HTMLElement): void {
    left = control;
    setTimeout(() => left === control && (left = undefined), 1000); // nobody took it
  },
  take(): HTMLElement | undefined {
    const control = left;
    left = undefined;
    return control;
  },
};
