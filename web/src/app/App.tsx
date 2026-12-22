import { RouterProvider } from "react-router/dom";

import { ConnectionError, messageOf } from "../api/errors";
import { useSession } from "../data/session";
import { Button } from "../ui/Button";
import { Logo } from "../ui/Logo";
import { Messages } from "../ui/Messages";
import { Empty } from "../ui/Page";
import { ConnectionLine } from "./ConnectionLine";
import { appRouter } from "./router";
import { SignInPage } from "./SignInPage";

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
  if (session.data) {
    return session.data.signed_in ? <RouterProvider router={appRouter()} /> : <SignInPage ended={session.data.ended} />;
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
