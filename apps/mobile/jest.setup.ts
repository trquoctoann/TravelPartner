// Keep Expo native modules deterministic in Jest unit/UI runs.
jest.mock("expo-secure-store", () => {
  const store = new Map<string, string>();
  return {
    WHEN_UNLOCKED_THIS_DEVICE_ONLY: 6,
    isAvailableAsync: jest.fn(async () => true),
    getItemAsync: jest.fn(async (key: string) => store.get(key) ?? null),
    setItemAsync: jest.fn(async (key: string, value: string) => {
      store.set(key, value);
    }),
    deleteItemAsync: jest.fn(async (key: string) => {
      store.delete(key);
    }),
  };
});

jest.mock("expo-file-system", () => {
  const files = new Map<string, string>();
  const dirs = new Set<string>(["file:///mock-docs"]);
  const norm = (uri: string): string => uri.replace(/\/+$/, "");

  return {
    documentDirectory: "file:///mock-docs/",
    EncodingType: {
      UTF8: "utf8",
      Base64: "base64",
    },
    getInfoAsync: jest.fn(async (fileUri: string) => {
      const key = norm(fileUri);
      if (files.has(key)) {
        return { exists: true, isDirectory: false };
      }
      if (dirs.has(key)) {
        return { exists: true, isDirectory: true };
      }
      return { exists: false, isDirectory: false };
    }),
    makeDirectoryAsync: jest.fn(async (fileUri: string) => {
      dirs.add(norm(fileUri));
    }),
    readAsStringAsync: jest.fn(async (fileUri: string) => {
      const key = norm(fileUri);
      const value = files.get(key);
      if (value === undefined) {
        throw new Error(`File not found: ${key}`);
      }
      return value;
    }),
    writeAsStringAsync: jest.fn(async (fileUri: string, contents: string) => {
      files.set(norm(fileUri), contents);
    }),
    moveAsync: jest.fn(async ({ from, to }: { from: string; to: string }) => {
      const src = norm(from);
      const dst = norm(to);
      const value = files.get(src);
      if (value === undefined) {
        throw new Error(`Move source not found: ${src}`);
      }
      files.delete(src);
      files.set(dst, value);
    }),
    deleteAsync: jest.fn(async (fileUri: string) => {
      const key = norm(fileUri);
      files.delete(key);
      dirs.delete(key);
      const prefix = `${key}/`;
      for (const existing of [...files.keys()]) {
        if (existing.startsWith(prefix)) {
          files.delete(existing);
        }
      }
      for (const existingDir of [...dirs]) {
        if (existingDir.startsWith(prefix)) {
          dirs.delete(existingDir);
        }
      }
    }),
    readDirectoryAsync: jest.fn(async (fileUri: string) => {
      const prefix = `${norm(fileUri)}/`;
      const children = new Set<string>();
      for (const existing of files.keys()) {
        if (existing.startsWith(prefix)) {
          const rest = existing.slice(prefix.length);
          const first = rest.split("/")[0];
          if (first) {
            children.add(first);
          }
        }
      }
      return [...children];
    }),
  };
});

jest.mock("expo-network", () => ({
  getNetworkStateAsync: jest.fn(async () => ({
    isConnected: true,
    isInternetReachable: true,
  })),
  addNetworkStateListener: jest.fn(() => ({
    remove: jest.fn(),
  })),
}));
