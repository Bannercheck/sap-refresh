"""Elle yapılacak adım: talimatı gösterir, kullanıcı onayına kadar bekler."""

from app.engine.handler import Ctx, StepResult


class ManualHandler:
    writes = False

    def commands(self, ctx: Ctx) -> list[str]:
        return []

    def run(self, ctx: Ctx) -> StepResult:
        instructions = ctx.step.params.get("instructions")
        if not isinstance(instructions, str) or not instructions.strip():
            return StepResult("failed", "manual adımında 'instructions' (talimat) eksik")
        return StepResult("waiting", instructions)
