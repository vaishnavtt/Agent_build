from typing import Dict, Any
from app.engine.handlers.base import BaseNodeHandler, get_node_meta
from app.engine.types import ExecutionContext


class OutputNodeHandler(BaseNodeHandler):
    """Terminal node collecting, formatting, and presenting final workflow results."""

    def __init__(self):
        super().__init__("Output")

    async def execute(
        self,
        node: Dict[str, Any],
        incoming_data: Dict[str, Any],
        context: ExecutionContext,
    ) -> Dict[str, Any]:
        _, _, config = get_node_meta(node, "Output")
        output_format = str(config.get("outputFormat", "json")).lower()

        primary_result: Any = incoming_data
        for key in ("output", "response", "result", "text"):
            if key in incoming_data and incoming_data[key] is not None:
                primary_result = incoming_data[key]
                break

        formatted_result: Any
        if output_format == "text":
            formatted_result = str(primary_result)
        elif output_format == "markdown":
            formatted_result = f"### Workflow Result\n\n{primary_result}"
        else:
            formatted_result = primary_result

        return {
            "result": formatted_result,
            "format": output_format,
            "raw": incoming_data,
            "status": "COMPLETED",
        }
