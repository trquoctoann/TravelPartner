/**
 * Fail-closed startup bootstrap & atomic diagnostic report persistence for the isolated
 * physical Android closure harness (`OFFSEC-01`).
 *
 * Security invariant:
 * `ExpoEncryptedFileVault.recoverPendingWipes()` MUST ALWAYS execute BEFORE any diagnostic
 * report JSON is read or parsed, and malformed/truncated diagnostic JSON MUST NEVER prevent
 * or abort pending wipe recovery.
 */

import type { KeyVaultPort, WipeRecoveryReport } from "../spike_offsec_doc_00/securityContracts";
import { ExpoEncryptedFileVault, type ExpoFileSystemPort } from "./nativeAdapters";

export interface FailClosedBootstrapResult<TReport extends Record<string, unknown>> {
  readonly recovery: WipeRecoveryReport;
  readonly report: TReport;
  readonly diagnosticReportRecoveredFromCorruption: boolean;
}

export async function runFailClosedClosureBootstrap<
  TReport extends Record<string, unknown>,
>(params: {
  readonly fileSystem: ExpoFileSystemPort;
  readonly keyVault: KeyVaultPort;
  readonly reportUri: string | null;
  readonly createDefaultReport: () => TReport;
}): Promise<FailClosedBootstrapResult<TReport>> {
  // 1. Security cleanup runs FIRST — completely independent of diagnostic files.
  const recovery = await ExpoEncryptedFileVault.recoverPendingWipes(
    params.fileSystem,
    params.keyVault
  );

  // 2. Load diagnostic report in an isolated try/catch so truncated/corrupt JSON resets
  //    cleanly without ever affecting wipe recovery or vault security state.
  const fallback = params.createDefaultReport();
  if (!params.reportUri) {
    return {
      recovery,
      report: fallback,
      diagnosticReportRecoveredFromCorruption: false,
    };
  }

  try {
    const info = await params.fileSystem.getInfoAsync(params.reportUri);
    if (!info.exists || info.isDirectory) {
      return {
        recovery,
        report: fallback,
        diagnosticReportRecoveredFromCorruption: false,
      };
    }
    const raw = await params.fileSystem.readAsStringAsync(params.reportUri, {
      encoding: "utf8",
    });
    const parsed: unknown = JSON.parse(raw);
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("Diagnostic report root is not a JSON object.");
    }
    return {
      recovery,
      report: {
        ...fallback,
        ...(parsed as Partial<TReport>),
      },
      diagnosticReportRecoveredFromCorruption: false,
    };
  } catch {
    try {
      await params.fileSystem.deleteAsync(params.reportUri, { idempotent: true });
    } catch {
      // Best-effort cleanup of corrupted diagnostic file.
    }
    return {
      recovery,
      report: fallback,
      diagnosticReportRecoveredFromCorruption: true,
    };
  }
}

/**
 * Atomically persist diagnostic JSON via temp staging + rename (`moveAsync`) so an
 * abrupt `SIGKILL` / `am force-stop` mid-write cannot leave truncated JSON behind.
 */
export async function writeDiagnosticReportAtomically(params: {
  readonly fileSystem: ExpoFileSystemPort;
  readonly reportUri: string;
  readonly report: unknown;
  readonly nonceHex: string;
}): Promise<void> {
  const tmpUri = `${params.reportUri}.${params.nonceHex}.tmp`;
  await params.fileSystem.writeAsStringAsync(tmpUri, JSON.stringify(params.report, null, 2), {
    encoding: "utf8",
  });
  await params.fileSystem.moveAsync({ from: tmpUri, to: params.reportUri });
}
