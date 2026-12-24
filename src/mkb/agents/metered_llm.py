"""Meter each actual LiteLLM request, including failed and retried calls."""
from google.adk.models.lite_llm import LiteLlm

from mkb import costs


class MeteredLiteLlm(LiteLlm):
    async def generate_content_async(self, llm_request, stream=False):
        identifier = costs.begin(self.model, "agent")
        status = "FAILED"
        try:
            async for response in super().generate_content_async(llm_request, stream=stream):
                if response.usage_metadata is not None:
                    costs.usage(identifier, response.usage_metadata, format="adk_litellm")
                yield response
            status = "COMPLETED"
        finally:
            costs.finish(identifier, status)
