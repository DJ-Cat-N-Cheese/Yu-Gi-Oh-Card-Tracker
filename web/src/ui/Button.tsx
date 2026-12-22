import type { ComponentProps, ReactNode } from "react";
import { Link, type LinkProps } from "react-router";

import { Icon } from "./Icon";
import type { IconShape } from "./icons";

interface Look {
  /** main: the one most likely action of a page. danger: leads to a loss. confirm: does it. */
  look?: "main" | "quiet" | "danger" | "confirm";
  small?: boolean;
  wide?: boolean;
}

function classes({ look, small, wide }: Look, icon = false): string {
  return ["btn", look && `btn--${look}`, small && "btn--small", wide && "btn--wide", icon && "btn--icon"]
    .filter(Boolean)
    .join(" ");
}

type ButtonProps = Look & Omit<ComponentProps<"button">, "className">;

/** `busy` keeps the button's place and focus and ignores further clicks. */
export function Button({ look, small, wide, busy = false, onClick, children, type = "button", ...rest }: ButtonProps & { busy?: boolean }) {
  return (
    <button
      {...rest}
      type={type}
      className={classes({ look, small, wide })}
      aria-busy={busy || undefined}
      onClick={(event) => (busy ? event.preventDefault() : onClick?.(event))}
    >
      {busy && <span className="spin" aria-hidden="true" />}
      {children}
    </button>
  );
}

/** A button with only an icon. `label` is its name and its tooltip. */
export function IconButton({ look = "quiet", icon, label, type = "button", ...rest }: Omit<ButtonProps, "children" | "small" | "wide"> & { icon: IconShape; label: string }) {
  return (
    <button {...rest} type={type} className={classes({ look }, true)} aria-label={label} data-tip={label}>
      <Icon name={icon} />
    </button>
  );
}

/** Goes to another page, looks like a button. */
export function ButtonLink({ look, small, wide, children, ...rest }: Look & Omit<LinkProps, "className"> & { children: ReactNode }) {
  return (
    <Link {...rest} className={classes({ look, small, wide })}>
      {children}
    </Link>
  );
}
