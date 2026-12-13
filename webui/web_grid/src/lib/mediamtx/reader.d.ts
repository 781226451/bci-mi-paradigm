export default class MediaMTXReader {
  constructor(config: {
    url: string;
    videoOnly: boolean;
    onTrack: (event: RTCTrackEvent) => void;
    onError: (error: string) => void;
  });

  close(): void;
}
