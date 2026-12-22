import { Link } from "react-router";

import { useSignOut } from "../data/session";
import { Icon } from "../ui/Icon";
import { Page } from "../ui/Page";
import { DOCUMENTATION_URL, PLACES_UNDER_MORE } from "./nav";

/** The phone's way to everything that is not in the bottom bar. */
export function Component() {
  const signOut = useSignOut();
  return (
    <Page title="More">
      <div className="places">
        {PLACES_UNDER_MORE.map((place) => (
          <Link key={place.to} to={place.to} className="place">
            <Icon name={place.icon} />
            {place.label}
          </Link>
        ))}
        <a className="place" href={DOCUMENTATION_URL} target="_blank" rel="noreferrer">
          <Icon name="info" />
          Documentation
        </a>
        <button type="button" className="place" disabled={signOut.isPending} onClick={() => signOut.mutate()}>
          <Icon name="signOut" />
          Log out
        </button>
      </div>
    </Page>
  );
}
