import { useEffect, useState } from "react";
import { RouterProvider } from "react-router/dom";

import { ConnectionError, messageOf } from "../api/errors";
import { useSession } from "../data/session";
import { Button } from "../ui/Button";
import { Logo } from "../ui/Logo";
import { Messages } from "../ui/Messages";
import { reloadPage } from "../ui/reloadPage";
import { say } from "../ui/say";
import { Empty } from "../ui/Page";
import { ConnectionLine } from "./ConnectionLine";
import { appRouter } from "./router";
import { signInPage } from "./signIn";

export function App() {
  return (
    <>
      <ConnectionLine />
      <Gate />
      <Messages />
    </>
  );
}

/** No page of the app is even loaded before the server has confirmed the session. */
function Gate() {
  const session = useSession();
  const { module: signIn, failed } = signInPage.useLater(session.data?.signed_in === false);
  const [open, setOpen] = useState(false);
  if (session.data) {
    const { signed_in: signedIn, expired } = session.data;
    const keep = signedIn || (open && expired === true); // what was typed there must not be lost
    if (open !== keep) setOpen(keep);
    return (
      <>
        {keep && <RouterProvider router={appRouter()} />}
        {!signedIn && (signIn ? (keep ? <signIn.SignInAgain /> : <signIn.SignInPage />) : failed && <NoSignIn />)}
      </>
    );
  }
  if (!session.error) return null; // answers within milliseconds; a loading picture would only flash
  const offline = session.error instanceof ConnectionError;
  return (
    <main className="alone">
      <Logo kind="animal" className="alone-mark" />
      <Empty
        icon="warning"
        title={offline ? "OpenYuGi cannot be reached" : messageOf(session.error)}
        action={!offline && <Button onClick={() => void session.refetch()}>Try again</Button>}
      >
        {offline && "Check that it is running and that this device is in the same network. This page opens by itself as soon as it answers."}
      </Empty>
    </main>
  );
}

/** Its file did not arrive. A message, so that what was typed on a page below can still be copied. */
function NoSignIn() {
  useEffect(() => {
    say("The sign-in page could not be loaded.", { bad: true, stays: true, action: { label: "Load again", run: () => void reloadPage() } });
  }, []);
  return null;
}
