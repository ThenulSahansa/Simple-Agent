import json
import os
import re
from textwrap import dedent
from datetime import datetime
from groq import BadRequestError, Groq, RateLimitError
import dotenv
from tools import Tools, load_project_instructions
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

console = Console()
AGENT_NAME = "OpenAgent"
AGENT_TAGLINE = "Open intelligence. Focused results."

tool_schema = [
    {
        "type": "function",
        "function": {
            "name": "create_subagent",
            "description": "Create and store a specialist subagent configuration.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "A unique name for the specialist.",
                    },
                    "instructions": {
                        "type": "string",
                        "description": "The specialist's operating instructions.",
                    },
                    "model": {
                        "type": "string",
                        "description": "Optional model name.",
                        "default": "qwen/qwen3.8-27b",
                    },
                    "max_tokens": {
                        "type": "integer",
                        "description": "Maximum response tokens.",
                        "default": 1024,
                        "minimum": 1,
                    },
                },
                "required": ["name", "instructions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_files_info",
            "description": (
                "List files and directories. Relative paths use the current "
                "process directory; absolute paths can inspect any local folder."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "directory": {
                        "type": "string",
                        "description": "A relative or absolute directory path.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_file_content",
            "description": "Read the contents of a local file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "The path of the file to read.",
                    },
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_to_file",
            "description": "Create or overwrite a file with the supplied content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "The path of the file to write.",
                    },
                    "content": {
                        "type": "string",
                        "description": "The text to write to the file.",
                    },
                },
                "required": ["file_path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "command_excecutor",
            "description": (
                "Execute a command and return its standard output, standard "
                "error, and exit status."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The command to execute.",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_python_files",
            "description": (
                "Run a local Python file with optional "
                "string arguments."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "The path of the Python file to run.",
                    },
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional arguments to pass to the Python script."
                        ),
                        "default": [],
                    },
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_tool",
            "description": "Search the internet for a query and return relevant results.",
            "parameters": {
                "type": "object",
                "properties": {
                    "search_string": {
                        "type": "string",
                        "description": "The terms to search for.",
                    },
                },
                "required": ["search_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "url_reader",
            "description": "Fetch and read the HTML source of a webpage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The HTTP or HTTPS URL to read.",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_application",
            "description": "Open a desktop application.",
            "parameters": {
                "type": "object",
                "properties": {
                    "application": {
                        "type": "string",
                        "description": (
                            "An executable name or full path anywhere on the "
                            "computer; it is not limited to the project folder."
                        ),
                    },
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional command-line arguments.",
                        "default": [],
                    },
                },
                "required": ["application"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_application",
            "description": (
                "Find the executable path of an installed desktop application "
                "outside the project directory."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "application": {
                        "type": "string",
                        "description": "Application name, executable, or full path.",
                    },
                },
                "required": ["application"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_application",
            "description": "Close desktop application processes by executable name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "process_name": {
                        "type": "string",
                        "description": "The executable name, such as notepad.exe.",
                    },
                },
                "required": ["process_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_patch",
            "description": "Apply a unified Git patch to make a focused code change.",
            "parameters": {
                "type": "object",
                "properties": {
                    "patch": {
                        "type": "string",
                        "description": "A complete unified Git patch.",
                    },
                },
                "required": ["patch"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_status",
            "description": "Show changed files in the current Git workspace.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_diff",
            "description": "Show the current unstaged Git diff.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_validation",
            "description": "Run the project's tests, lint, or build command after changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The validation command to run.",
                    },
                },
                "required": ["command"],
            },
        },
    },
]

AVAILABLE_TOOL_NAMES = tuple(
    tool["function"]["name"] for tool in tool_schema
)

tools = Tools()
MODEL = "qwen/qwen3.8-27b"
MAX_TOOL_ROUNDS = 15
MAX_OUTPUT_TOKENS = 768
PLAN_MAX_OUTPUT_TOKENS = 1024

SYSTEM_PROMPT = f"""
You are an AI coding agent. Inspect relevant files, make focused changes, and
validate them. Use relative paths from the current process directory or
absolute paths. Never claim success unless a tool confirms it. Before using a
tool that can modify files, execute code, run commands, or affect applications,
explain that the user will be asked for permission.

Available tools:
You may call only these exact tool names: {", ".join(AVAILABLE_TOOL_NAMES)}.
Never invent aliases or descriptive names such as open_notepad_and_type.
Use find_application before open_application when the executable path is
unknown. Use search_tool for web searches and url_reader for webpage contents.
Use apply_patch for edits whenever possible. Inspect git_status and git_diff
around changes. After modifying files, use run_validation before finishing.
Use valid JSON tool arguments with escaped strings. Explain errors clearly.
"""

def plan_directory_name(user_message):
    """Return a safe, readable directory name derived from a user request."""
    directory_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", user_message)
    directory_name = re.sub(r"\s+", " ", directory_name).strip().rstrip(".")
    return (directory_name or "unnamed-request")[:120]

def create_plan(client, user_message, model=MODEL):
    """Create and persist a Markdown execution plan before using any tools."""
    planning_prompt = f"""
Create an execution plan for this coding-agent request:

{user_message}

The agent has at most {MAX_TOOL_ROUNDS} tool-call rounds. The available tools
are: {", ".join(tool["function"]["name"] for tool in tool_schema)}.
Decide which tools are needed, the order in which to use them, and how many
subagents should be deployed. Only recommend subagents when parallel or
specialized work makes them useful. The plan must be actionable and concise.
Return Markdown only with these headings:
## Objective
## Tool budget
## Subagents
## Execution steps
## Validation
"""
    response = request_completion(
        client,
        [
            {
                "role": "system",
                "content": (
                    "You are a planning specialist. Do not execute tools or "
                    "claim that any work has been completed."
                ),
            },
            {"role": "user", "content": planning_prompt},
        ],
        model,
        include_tools=False,
        status_text="Planning: preparing execution plan...",
    )
    plan = response.choices[0].message.content or ""
    if not plan.strip():
        raise RuntimeError("Planning response was empty.")

    brain_directory = os.path.join(
        os.getcwd(),
        "Brain",
        plan_directory_name(user_message),
    )
    if os.path.exists(brain_directory):
        brain_directory = os.path.join(
            os.path.dirname(brain_directory),
            f"{os.path.basename(brain_directory)}-"
            f"{datetime.now().strftime('%Y%m%d-%H%M%S')}",
        )
    os.makedirs(brain_directory, exist_ok=False)
    plan_path = os.path.join(brain_directory, "Plan.MD")
    with open(plan_path, "w", encoding="utf-8") as plan_file:
        plan_file.write(plan.rstrip() + "\n")
    console.print(f"[grey58]Plan saved: {plan_path}[/]")
    return plan, plan_path

def normalize_tool_name(name):
    return name.split("<|", 1)[0]


def is_tool_validation_error(error):
    """Return whether the provider rejected an unknown or malformed tool call."""
    error_text = str(error).lower()
    return (
        "not in request.tools" in error_text
        or "tool_use_failed" in error_text
        or "parse tool call arguments" in error_text
    )

def startup_splash():
    """Display the static OpenAgent banner at the start of the session."""
   banner = dedent(
       r"""
                _______  _______  _______  _        _______  _______  _______  _       _________
       (  ___  )(  ____ )(  ____ \( (    /|(  ___  )(  ____ \(  ____ \( (    /|\__   __/
       | (   ) || (    )|| (    \/|  \  ( || (   ) || (    \/|  (    \/|  \  ( |   ) (
       | |   | || (____)|| (__    |   \ | || (___) || |      | (__    |   \ | |   | |
       | |   | ||  _____)|  __)   | (\ \) ||  ___  || | ____ |  __)   | (\ \) |   | |
       | |   | || (      | (      | | \   || (   ) || | \_  )| (      | | \   |   | |
       | (___) || )      | (____/\| )  \  || )   ( || (___) || (____/\| )  \  |   | |
       (_______)|/       (_______/|/    )_)|/     \|(_______)(_______/|/    )_)   )_(
       """
   ).strip("\n")

    console.print(
       f"[bold bright_cyan]{banner}[/]\n"
        f"[bold bright_white]{AGENT_NAME}[/]\n"
        f"[italic bright_magenta]{AGENT_TAGLINE}[/]\n"
    )

def execute_tool_call(tool_call):
    name = normalize_tool_name(tool_call.function.name or "")
    try:
        arguments = json.loads(tool_call.function.arguments or "{}")
    except json.JSONDecodeError as error:
        return f"Error: invalid arguments for tool {name}: {error}"

    if not isinstance(arguments, dict):
        return f"Error: arguments for tool {name} must be a JSON object."

    available_tools = {
        "create_subagent": tools.create_subagent,
        "get_files_info": tools.get_files_info,
        "find_application": tools.find_application,
        "get_file_content": tools.get_file_content,
        "write_to_file": tools.write_to_file,
        "command_excecutor": tools.command_excecutor,
        "run_python_files": tools.run_python_files,
        "search_tool": tools.search_tool,
        "url_reader": tools.url_reader,
        "open_application": tools.open_application,
        "close_application": tools.close_application,
        "apply_patch": tools.apply_patch,
        "git_status": tools.git_status,
        "git_diff": tools.git_diff,
        "run_validation": tools.run_validation,
    }

    selected_tool = available_tools.get(name)
    if selected_tool is None:
        return f"Error: Tool {name} not found."

    display_arguments = {
        key: value
        for key, value in arguments.items()
        if key != "content"
    }
    if "content" in arguments:
        display_arguments["content"] = (
            f"<{len(str(arguments['content']))} characters>"
        )
    console.print(
        f"[grey58]Tool: [bold]{name}[/] "
        f"Arguments: {display_arguments}[/]"
    )
    if name == "command_excecutor":
        console.print(
            f"[grey58]Processing command: "
            f"[bold]{arguments.get('command', '')}[/][/]"
        )

    try:
        with console.status(
            f"[grey58]Running tool [bold]{name}[/]...[/]",
            spinner="dots",
        ):
            result = selected_tool(**arguments)
    except TypeError as error:
        return f"Error: invalid arguments for tool {name}: {error}"
    except Exception as error:
        return f"Error while running tool {name}: {error}"

    return str(result)

def assistant_message(response_message):
    message = {
        "role": "assistant",
        "content": response_message.content or "",
    }
    if response_message.tool_calls:
        message["tool_calls"] = [
            {
                "id": tool_call.id,
                "type": "function",
                "function": {
                    "name": normalize_tool_name(tool_call.function.name),
                    "arguments": tool_call.function.arguments or "{}",
                },
            }
            for tool_call in response_message.tool_calls
        ]
    return message

def request_completion(
    client,
    messages,
    model,
    include_tools=True,
    response_format=None,
    status_text="Thinking: preparing a response...",
):
    request = {
        "model": model,
        "messages": messages,
        "max_tokens": (
            PLAN_MAX_OUTPUT_TOKENS
            if status_text.startswith("Planning:")
            else MAX_OUTPUT_TOKENS
        ),
    }
    if include_tools:
        request["tools"] = tool_schema
        request["tool_choice"] = "auto"
    if response_format is not None:
        request["response_format"] = response_format
    with console.status(
        f"[grey58]{status_text}[/]",
        spinner="dots",
    ):
        return client.chat.completions.create(**request)

def recover_tool_call(client, messages, model):
    available_names = ", ".join(AVAILABLE_TOOL_NAMES)
    recovery_messages = messages + [
        {
            "role": "user",
            "content": (
                "The previous tool call was malformed. Return exactly one JSON "
                "object with this shape and no markdown: "
                '{"name":"tool_name","arguments":{...}}. '
                f"The only valid tool names are: {available_names}. "
                "Do not invent a tool name or use XML tool-call syntax. "
                "Use valid JSON string values. "
                "Do not explain anything."
            ),
        }
    ]
    response = request_completion(
        client,
        recovery_messages,
        model,
        include_tools=False,
        response_format={"type": "json_object"},
    )
    content = response.choices[0].message.content or ""
    try:
        recovered_call = json.loads(content)
    except json.JSONDecodeError as error:
        return f"Error: recovery response was not valid JSON: {error}"

    if (
        not isinstance(recovered_call, dict)
        or not isinstance(recovered_call.get("name"), str)
        or not isinstance(recovered_call.get("arguments"), dict)
    ):
        return "Error: recovery response did not contain a valid tool action."
    recovered_name = normalize_tool_name(recovered_call["name"])
    if recovered_name not in AVAILABLE_TOOL_NAMES:
        return (
            "Error: recovery selected unavailable tool "
            f"{recovered_name!r}. Available tools: {available_names}"
        )

    return type(
        "RecoveredToolCall",
        (),
        {
            "id": "recovered-tool-call",
            "function": type(
                "RecoveredFunction",
                (),
                {
                    "name": recovered_name,
                    "arguments": json.dumps(recovered_call["arguments"]),
                },
            )()
        },
    )()

def run_agent(client, user_message, model=MODEL):
    tools.begin_request()
    invalid_tool_retries = 0
    plan, plan_path = create_plan(client, user_message, model)
    project_instructions = load_project_instructions()
    instruction_context = (
        f"\n\n{project_instructions}" if project_instructions else ""
    )
    messages = [
        {
            "role": "system",
            "content": (
                f"{SYSTEM_PROMPT}\n\n"
                "An execution plan was created before tool use. Follow it, "
                "stay within the stated tool budget, and report deviations.\n"
                f"Plan file: {plan_path}\n\n{plan}{instruction_context}"
            ),
        },
        {
            "role": "user",
            "content": (
                f"User request: {user_message}"
            ),
        },
    ]

    for round_number in range(MAX_TOOL_ROUNDS):
        try:
            response = request_completion(
                client,
                messages,
                model,
                status_text=(
                    f"Thinking: analyzing request "
                    f"(step {round_number + 1}/{MAX_TOOL_ROUNDS})..."
                ),
            )
        except BadRequestError as error:
            error_text = str(error)
            if not is_tool_validation_error(error):
                raise

            if "not in request.tools" in error_text.lower():
                invalid_tool_retries += 1
                if invalid_tool_retries > 2:
                    return (
                        "Error: the model repeatedly selected an unavailable "
                        f"tool. Available tools: {', '.join(AVAILABLE_TOOL_NAMES)}"
                    )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your last tool selection was rejected because the "
                            "tool name is not registered. Do not emit XML "
                            "tool-call syntax. Select exactly one tool from this "
                            f"allowlist: {', '.join(AVAILABLE_TOOL_NAMES)}."
                        ),
                    }
                )
                continue

            recovered_call = recover_tool_call(client, messages, model)
            if isinstance(recovered_call, str):
                return recovered_call
            messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": recovered_call.id,
                            "type": "function",
                            "function": {
                                "name": normalize_tool_name(
                                    recovered_call.function.name
                                ),
                                "arguments": recovered_call.function.arguments,
                            },
                        }
                    ],
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": recovered_call.id,
                    "name": normalize_tool_name(recovered_call.function.name),
                    "content": execute_tool_call(recovered_call),
                }
            )
            continue

        response_message = response.choices[0].message
        messages.append(assistant_message(response_message))

        if not response_message.tool_calls:
            if tools.has_mutations and not tools.validation_completed:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Files were modified but validation has not run. "
                            "Use run_validation with the narrowest appropriate "
                            "test, lint, or syntax-check command before finishing."
                        ),
                    }
                )
                continue
            return response_message.content or "The model returned an empty response."

        console.print(
            "[grey58]Thinking: selecting "
            f"{len(response_message.tool_calls)} tool(s)...[/]"
        )

        for tool_call in response_message.tool_calls:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": normalize_tool_name(tool_call.function.name),
                    "content": execute_tool_call(tool_call),
                }
            )

    return "Error: maximum tool-call rounds reached before a final response."

def main():
    dotenv.load_dotenv()
    client = Groq()

    startup_splash()
    console.print(
        Panel(
            f"[bold green]{AGENT_NAME} ready[/]\n"
            "Type [bold]exit[/] or [bold]quit[/] to stop.",
            title=AGENT_NAME,
            border_style="green",
        )
    )
    while True:
        try:
            user_message = console.input("\n[bold blue]You:[/] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[bold green]Goodbye.[/]")
            break

        if user_message.lower() in {"exit", "quit"}:
            console.print("[bold green]Goodbye.[/]")
            break
        if not user_message:
            continue

        try:
            answer = run_agent(client, user_message)
            console.print(
                Panel(
                    Markdown(answer),
                    title="Agent",
                    border_style="cyan",
                )
            )
        except RateLimitError as error:
            headers = error.response.headers
            console.print(
                Panel(
                    "Rate limit hit.\n"
                    f"Retry-After: {headers.get('retry-after', 'unknown')}",
                    title="Rate limit",
                    border_style="yellow",
                )
            )
        except Exception as error:
            console.print(
                Panel(
                    f"{error}",
                    title="Agent error",
                    border_style="red",
                )
            )
        
if __name__ == "__main__":
    main()