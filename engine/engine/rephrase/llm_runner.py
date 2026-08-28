class LocalRephraser:
    def __init__(self, model_path: str | None = None):
        self.model_path = model_path
        self._llm = None

    def rephrase(self, text: str) -> str:
        if not self.model_path:
            return text
        if self._llm is None:
            try:
                from llama_cpp import Llama
            except ImportError as error:
                raise RuntimeError(
                    "llama-cpp-python is required for local rephrasing"
                ) from error
            self._llm = Llama(model_path=self.model_path, n_ctx=2048, verbose=False)
        prompt = (
            "Rewrite the transcript for clarity and fluency. Preserve meaning, names, "
            "language mix, and facts. Do not add information. Output only the rewrite.\n\n"
            "Transcript:\n" + text
        )
        result = self._llm(prompt, max_tokens=1024, temperature=0.1, stop=["\n\n"])
        return result["choices"][0]["text"].strip()
