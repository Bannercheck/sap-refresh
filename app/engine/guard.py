"""SID koruması: yazan adımlardan önce bağlı sistemin SID'ini doğrular."""

from app.engine.inventory import System
from app.engine.runner import Runner


class SidMismatch(Exception):
    pass


SID_COMMAND = "echo $SAPSYSTEMNAME"


def verify_sid(system: System, runner: Runner) -> None:
    result = runner.run(SID_COMMAND)
    if result.exit_code != 0:
        raise SidMismatch(
            f"SID okunamadı (çıkış kodu {result.exit_code}); beklenen {system.sid}"
        )
    actual = result.stdout.strip()
    if not actual:
        raise SidMismatch(f"SID okunamadı (boş çıktı); beklenen {system.sid}")
    if actual in system.forbidden_sids:
        raise SidMismatch(f"Bağlı sistem {actual} yasak SID listesinde; beklenen {system.sid}")
    if actual != system.sid:
        raise SidMismatch(f"SID uyuşmazlığı: beklenen {system.sid}, bağlı sistem {actual}")
