import { create } from 'zustand';

const useNotificationsStore = create((set, get) => ({
  notifications: [],
  unreadCount: 0,
  isLoading: false,
  error: null,
  lastFetched: null,

  setNotifications: (notifications) => {
    const unreadCount = notifications.filter((n) => !n.is_dismissed).length;
    set({
      notifications,
      unreadCount,
      lastFetched: new Date().toISOString(),
    });
  },

  addNotification: (notification) => {
    set((state) => {
      const exists = state.notifications.some(
        (n) => n.notification_key === notification.notification_key
      );
      if (exists) {

        const updatedNotifications = state.notifications.map((n) =>
          n.notification_key === notification.notification_key
            ? { ...n, ...notification }
            : n
        );
        return {
          notifications: updatedNotifications,
          unreadCount: updatedNotifications.filter((n) => !n.is_dismissed)
            .length,
        };
      }

      const newNotifications = [notification, ...state.notifications];
      return {
        notifications: newNotifications,
        unreadCount: newNotifications.filter((n) => !n.is_dismissed).length,
      };
    });
  },

  dismissNotification: (notificationKey) => {
    set((state) => {
      const notifications = state.notifications.map((n) =>
        n.notification_key === notificationKey
          ? { ...n, is_dismissed: true }
          : n
      );
      return {
        notifications,
        unreadCount: notifications.filter((n) => !n.is_dismissed).length,
      };
    });
  },

  dismissAllNotifications: () => {
    set((state) => ({
      notifications: state.notifications.map((n) => ({
        ...n,
        is_dismissed: true,
      })),
      unreadCount: 0,
    }));
  },

  removeNotification: (notificationKey) => {
    set((state) => {
      const notifications = state.notifications.filter(
        (n) => n.notification_key !== notificationKey
      );
      return {
        notifications,
        unreadCount: notifications.filter((n) => !n.is_dismissed).length,
      };
    });
  },

  setUnreadCount: (count) => {
    set({ unreadCount: count });
  },

  setLoading: (isLoading) => {
    set({ isLoading });
  },

  setError: (error) => {
    set({ error });
  },

  getNotificationsByType: (type) => {
    return get().notifications.filter((n) => n.notification_type === type);
  },

  getUnreadNotifications: () => {
    return get().notifications.filter((n) => !n.is_dismissed);
  },
}));

export default useNotificationsStore;
