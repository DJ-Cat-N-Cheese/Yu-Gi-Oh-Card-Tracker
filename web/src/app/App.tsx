import { useState } from "react";
import { RouterProvider } from "react-router/dom";

import { ConnectionError, messageOf } from "../api/errors";
import { onUnseenFailure } from "../data/change";
import { useSession } from "../data/session";
import { Button } from "../ui/Button";
import { Logo } from "../ui/Logo";
import { Messages } from "../ui/Messages";
import { Empty } from "../ui/Page";
import { say } from "../ui/say";
import { ConnectionLine } from "./ConnectionLine";
import { appRouter } from "./router";
import { SignInAgain, SignInPage } from "./SignInPage";

onUnseenFailure((problem) => say(problem.text, { bad: true }));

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
  const [open, setOpen] = useState(false);
  if (session.data) {
    const { signed_in: signedIn, ended } = session.data;
    const keep = signedIn || (open && ended === "expired"); // what was typed there must not be lost
    if (open !== keep) setOpen(keep);
    if (!keep) return <SignInPage />;
    return (
      <>
        <RouterProvider router={appRouter()} />
        {!signedIn && <SignInAgain />}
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
