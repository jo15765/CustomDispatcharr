
import { create } from 'zustand';

const useVideoStore = create((set) => ({
  isVisible: false,
  streamUrl: null,
  contentType: 'live',
  metadata: null,

  showVideo: (url, type = 'live', metadata = null) =>
    set({
      isVisible: true,
      streamUrl: url,
      contentType: type,
      metadata: metadata,
    }),

  hideVideo: () =>
    set({
      isVisible: false,
      streamUrl: null,
      contentType: 'live',
      metadata: null,
    }),
}));

export default useVideoStore;
