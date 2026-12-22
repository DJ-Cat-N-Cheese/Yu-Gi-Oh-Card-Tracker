import { type RefObject, useEffect, useRef, useState } from "react";

import { messageOf } from "../api/errors";
import { sharePicture } from "./recorder";

export interface Sharing {
  isOn: boolean;
  isStarting: boolean;
  problem: string | undefined;
  start: () => Promise<void>;
  stop: () => void;
}

/** Keeps the present picture of the camera shown in `video` in the private folder, until the page is left. */
export function useSharing(video: RefObject<HTMLVideoElement | null>, rotation: number): Sharing {
  const turned = useRef(rotation);
  useEffect(() => {
    turned.current = rotation;
  }, [rotation]);
  const end = useRef<() => void>(undefined);
  const isHere = useRef(true);
  const [isOn, setOn] = useState(false);
  const [isStarting, setStarting] = useState(false);
  const [problem, setProblem] = useState<string>();
  useEffect(() => {
    isHere.current = true;
    return () => {
      isHere.current = false;
      end.current?.();
    };
  }, []);
  const start = async () => {
    setStarting(true);
    setProblem(undefined);
    try {
      const stop = await sharePicture(video.current!, () => turned.current, () => {
        end.current = undefined;
        setOn(false);
      });
      end.current = stop;
      setOn(true);
      if (!isHere.current) stop();
    } catch (error) {
      setProblem(messageOf(error));
    }
    setStarting(false);
  };
  return { isOn, isStarting, problem, start, stop: () => end.current?.() };
}
