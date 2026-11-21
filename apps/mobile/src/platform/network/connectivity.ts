import * as Network from "expo-network";

export type OfflineListener = (isOffline: boolean) => void;

export interface ConnectivityMonitor {
  isCurrentlyOffline(): Promise<boolean>;
  subscribe(listener: OfflineListener): () => void;
}

export function isNetworkStateOffline(state: {
  readonly isConnected?: boolean | null;
  readonly isInternetReachable?: boolean | null;
}): boolean {
  if (state.isConnected === false) {
    return true;
  }
  if (state.isInternetReachable === false) {
    return true;
  }
  return false;
}

/**
 * Runtime connectivity monitor backed by expo-network so online/offline transitions update the
 * foundation shell dynamically during normal app usage.
 */
export class ExpoConnectivityMonitor implements ConnectivityMonitor {
  async isCurrentlyOffline(): Promise<boolean> {
    const state = await Network.getNetworkStateAsync();
    return isNetworkStateOffline(state);
  }

  subscribe(listener: OfflineListener): () => void {
    const subscription = Network.addNetworkStateListener((state) => {
      listener(isNetworkStateOffline(state));
    });
    return () => {
      subscription.remove();
    };
  }
}

/** Deterministic connectivity monitor for unit and UI transition tests. */
export class ControllableConnectivityMonitor implements ConnectivityMonitor {
  private offline: boolean;
  private readonly listeners = new Set<OfflineListener>();

  constructor(initialOffline = false) {
    this.offline = initialOffline;
  }

  async isCurrentlyOffline(): Promise<boolean> {
    return this.offline;
  }

  subscribe(listener: OfflineListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  setOffline(nextOffline: boolean): void {
    this.offline = nextOffline;
    for (const listener of this.listeners) {
      listener(nextOffline);
    }
  }
}
