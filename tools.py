import os
import shutil
import ssl
import subprocess
import tempfile
from pathlib import Path
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from urllib.request import Request, urlopen

from subagent_creator import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODEL,
    Subagent,
    SubagentCreator,
)

try:
    import certifi
except ImportError:
    certifi = None

MAX_CHARS = 10000
MAX_SEARCH_RESULTS = 5
MAX_SEARCH_OUTPUT_CHARS = 1800
MAX_WEB_CONTENT_CHARS = 3000
MAX_COMMAND_OUTPUT_CHARS = 12000
MAX_INSTRUCTION_BYTES = 32768


class WorkspacePolicy:
    """Keep local file and command operations inside an explicit workspace."""

    def __init__(self, root=None, mode=None):
        self.root = Path(root or os.getcwd()).resolve()
        self.mode = mode or os.environ.get("OPENAGENT_SANDBOX", "workspace_write")
        if self.mode not in {"read_only", "workspace_write", "full_access"}:
            raise ValueError(
                "OPENAGENT_SANDBOX must be read_only, workspace_write, or full_access"
            )

    def resolve(self, path):
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        return candidate.resolve()

    def check_path(self, path, *, write=False):
        resolved = self.resolve(path)
        if write and self.mode == "read_only":
            raise PermissionError("workspace is read-only")
        if self.mode != "full_access":
            try:
                resolved.relative_to(self.root)
            except ValueError as error:
                raise PermissionError(
                    f"path is outside the workspace: {resolved}"
                ) from error
        return resolved

    def check_command(self, command):
        if self.mode == "full_access":
            return
        lowered = command.lower()
        if any(token in lowered for token in ("del ", "erase ", "rmdir ", "format ")):
            raise PermissionError("potentially destructive command blocked by workspace policy")


def load_project_instructions(root=None):
    """Load layered AGENTS instructions from the workspace and its parents."""
    workspace = Path(root or os.getcwd()).resolve()
    instruction_files = []
    current = workspace
    while True:
        for filename in ("AGENTS.override.md", "AGENTS.md"):
            candidate = current / filename
            if candidate.is_file():
                instruction_files.append(candidate)
                break
        if current.parent == current:
            break
        current = current.parent
    chunks = []
    total_bytes = 0
    for path in reversed(instruction_files):
        content = path.read_text(encoding="utf-8")
        encoded_size = len(content.encode("utf-8"))
        if total_bytes + encoded_size > MAX_INSTRUCTION_BYTES:
            break
        chunks.append(f"Instructions from {path}:\n{content.strip()}")
        total_bytes += encoded_size
    return "\n\n".join(chunks)

class Tools():
    def __init__(self, approval_callback=None, workspace_root=None, sandbox_mode=None):
        """
        Initialize the Tools class.

        Inputs:
            None
        Output:
            A Tools instance ready to use the available file and command tools.
        """
        self.subagent_creator = SubagentCreator()
        self.subagents = {}
        self.approval_callback = approval_callback or self._default_approval
        self.policy = WorkspacePolicy(workspace_root, sandbox_mode)
        self.has_mutations = False
        self.validation_completed = False

    def begin_request(self):
        self.has_mutations = False
        self.validation_completed = False

    def _path(self, path, *, write=False):
        try:
            return self.policy.check_path(path, write=write)
        except PermissionError as error:
            raise PermissionError(str(error)) from error

    @staticmethod
    def _default_approval(action, details):
        try:
            answer = input(f"\nPermission required to {action}: {details}\nAllow? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            return False
        return answer.strip().lower() in {"y", "yes"}

    def _approved(self, action, details):
        if self.approval_callback(action, details):
            return True
        return f"Permission denied: {action} was not approved."

    def create_subagent(
        self,
        name,
        instructions,
        model=DEFAULT_MODEL,
        max_tokens=DEFAULT_MAX_TOKENS,
    ):
        """
        Create and store a specialist subagent configuration.

        Inputs:
            name: A non-empty name for the subagent.
            instructions: The specialist instructions for the subagent.
            model: The model used when the subagent is run.
            max_tokens: The maximum response tokens.
        Output:
            The created Subagent instance. Returns an error message when the
            configuration is invalid or a name is already registered.
        """
        if not isinstance(name, str) or not name.strip():
            return "Error: name must be a non-empty string"
        if name.strip() in self.subagents:
            return f"Error: subagent already exists: {name.strip()}"

        try:
            subagent = self.subagent_creator.create(
                name,
                instructions,
                model=model,
                max_tokens=max_tokens,
            )
        except ValueError as error:
            return f"Error creating subagent: {error}"

        self.subagents[subagent.name] = subagent
        return subagent

    def get_files_info(self, directory=None):
        """
        Get the files and their details in a directory.

        Inputs:
            directory: A relative or absolute directory path. Defaults to the
                process's current directory.
        Output:
            A list containing each item's name, size, directory status, and path.
            Returns an error message if the directory cannot be read.
        """
        if directory is None:
            directory = os.getcwd()
        try:
            abs_directory = self._path(directory)
        except PermissionError as error:
            return f"Permission denied: {error}"

        if not os.path.isdir(abs_directory):
            return f"Error: directory not found: {directory}"

        final_response = ""

        try:
            contents = os.listdir(abs_directory)
        except OSError as error:
            return f"Error listing directory {directory}: {error}"
        for content in contents:
            content_path = os.path.join(abs_directory, content)
            is_dir = os.path.isdir(content_path)
            try:
                size = os.path.getsize(content_path)
            except OSError:
                size = 0
            final_response += f"- {content}: file_size={size}, is_dir={is_dir}, path={content_path}\n"

        return final_response

    def get_file_content(self, file_path):
        """
        Read the contents of a file.

        Inputs:
            file_path: The path of the file to read.
        Output:
            The file contents, truncated at MAX_CHARS(=10000) when necessary.
            Returns an error message if the path does not identify a file.
        """
        try:
            abs_file_path = self._path(file_path)
        except PermissionError as error:
            return f"Permission denied: {error}"

        if not os.path.isfile(abs_file_path):
            return f"Error: {file_path} not an a file"

        try:
            with open(abs_file_path, "r") as file:
                content = file.read(MAX_CHARS)
                if len(content) >= MAX_CHARS:
                    content += f"\n...File: {file_path} truncated at {str(MAX_CHARS)} charactors"
            return content

        except Exception as e:
            return "Exception reading this file: {e}"

    def write_to_file(self, file_path, content):
        """
        Write content to a file.

        Inputs:
            file_path: The path of the file to write.
            content: The text to write to the file.
        Output:
            A success message containing the file path and character count.
            Returns an error message if the file cannot be written.
        """
        try:
            abs_file_path = self._path(file_path, write=True)
        except PermissionError as error:
            return f"Permission denied: {error}"
        approval = self._approved("write to a file", abs_file_path)
        if approval is not True:
            return approval

        if not os.path.isfile(abs_file_path):
            parent_dir = os.path.dirname(abs_file_path)
            if not os.path.isdir(parent_dir):
                try:
                    os.makedirs(parent_dir)
                except Exception as e:
                    return f"Could not create the {parent_dir}: {e}"

        try:    
            with open(abs_file_path, "w") as file:
                file.write(content)
            self.has_mutations = True
            return f"Successfully wrote to {file_path} ({len(content)}) characters."
        except Exception as e:
                return f"Exception while writing {file_path}: {e}"


    def command_excecutor(self, command):
        """
        Execute a shell command and collect its output.

        Inputs:
            command: The command and its arguments as a space-separated string.
        Output:
            STDOUT: Standard output from the command execution.
            STDERR: Standard error from the command execution.
            Process exited with code: Included when the command fails.
            No output produced: Returned when the command produces no output.
            Returns an exception message if command execution fails.
        """
        try:
            self.policy.check_command(command)
        except PermissionError as error:
            return f"Permission denied: {error}"
        approval = self._approved("execute a shell command", command)
        if approval is not True:
            return approval
        try:
            response = subprocess.run(
                command,
                shell=True,
                cwd=self.policy.root,
                text=True,
                capture_output=True,
                timeout=120,
            )

            output_string =  f"STDOUT:{response.stdout}\nSTDERR:{response.stderr}"
            if response.returncode != 0:
                output_string += f"Process exited with code: {response.returncode}"
            if response.stdout == "" and response.stderr == "":
                output_string = "No output produced"
            return output_string[:MAX_COMMAND_OUTPUT_CHARS]
        except subprocess.TimeoutExpired:
            return f"Error: command timed out after 120 seconds: {command}"
        except OSError as error:
            return f"Error executing command {command}: {error}"

    def apply_patch(self, patch):
        """Validate and apply a unified Git patch after explicit approval."""
        if not isinstance(patch, str) or not patch.strip():
            return "Error: patch must be a non-empty string"
        if self.policy.mode == "read_only":
            return "Permission denied: workspace is read-only."
        approval = self._approved("apply a patch", patch[:500])
        if approval is not True:
            return approval
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".patch", delete=False
            ) as patch_file:
                patch_file.write(patch)
                patch_path = patch_file.name
            response = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", patch_path],
                cwd=self.policy.root,
                text=True,
                capture_output=True,
                timeout=30,
            )
            if response.returncode != 0:
                return f"Error applying patch: {response.stderr.strip()}"
            self.has_mutations = True
            return "Patch applied successfully."
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"Error applying patch: {error}"
        finally:
            if "patch_path" in locals():
                try:
                    os.unlink(patch_path)
                except OSError:
                    pass

    def git_status(self):
        return self._git_command(["status", "--short"])

    def git_diff(self):
        return self._git_command(["diff", "--", "."])

    def _git_command(self, arguments):
        try:
            response = subprocess.run(
                ["git", *arguments],
                cwd=self.policy.root,
                text=True,
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"Error running git: {error}"
        if response.returncode != 0:
            return f"Error running git: {response.stderr.strip()}"
        return (response.stdout or "No changes.")[:MAX_COMMAND_OUTPUT_CHARS]

    def run_validation(self, command):
        """Run a project validation command and record that validation occurred."""
        result = self.command_excecutor(command)
        self.validation_completed = not result.startswith(("Error:", "Permission denied:"))
        return result

    def run_python_files(self, file_path: str, args=None):
        """
        Run a Python file.

        Inputs:
            file_path: The path of the Python file to run.
            args: Any arguments to pass to the Python script.
        Output:
            STDOUT: Standard output from the file execution.
            STDERR: Standard error from the file execution.
            No output produced: Returned when the file produces no output.
            Process exited with code: Included when execution fails.
            Returns an error message when the file is invalid or execution
            fails.
        """
        
        args = [] if args is None else args
        try:
            abs_file_path = self._path(file_path)
        except PermissionError as error:
            return f"Permission denied: {error}"
        if not os.path.isfile(abs_file_path):
            return f"Error: {file_path} is not a file"
        if not file_path.endswith(".py"):
            return f"Error: {file_path} is not a python file"
        approval = self._approved("run a Python file", abs_file_path)
        if approval is not True:
            return approval

        try:
            if args == []:
                response = subprocess.run(
            ["python", abs_file_path], text=True, capture_output=True, timeout=30
        )
            else:
                response = subprocess.run(
                            ["python", abs_file_path] + args, text=True, capture_output=True, timeout=30
                        )

            output_string =  f"STDOUT:{response.stdout}\nSTDERR:{response.stderr}"

            if response.returncode != 0:
                output_string += f"Process exited with code: {response.returncode}"
            if response.stdout == "" and response.stderr == "":
                output_string = "No output produced"
            return output_string
        except Exception as e:
            return f"Error excecuting {file_path}, {e}"

    def search_tool(self, search_string):
        """
        Search the internet for a string using DuckDuckGo.

        Inputs:
            search_string: The terms to search for.
        Output:
            A formatted list of search results containing each result's title,
            URL, and description. Returns an error message if the query is
            empty or the search request fails.
        """
        if not isinstance(search_string, str) or not search_string.strip():
            return "Error: search_string must be a non-empty string"

        class SearchResultsParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.results = []
                self._current_result = None
                self._capture_title = False
                self._capture_snippet = False

            def handle_starttag(self, tag, attrs):
                attributes = dict(attrs)
                classes = attributes.get("class", "").split()

                if tag == "a" and "result-link" in classes:
                    self._current_result = {
                        "title": "",
                        "url": attributes.get("href", ""),
                        "snippet": "",
                    }
                    self._capture_title = True
                elif "result-snippet" in classes:
                    self._capture_snippet = True

            def handle_data(self, data):
                if self._current_result is None:
                    return
                if self._capture_title:
                    self._current_result["title"] += data
                elif self._capture_snippet:
                    self._current_result["snippet"] += data

            def handle_endtag(self, tag):
                if self._capture_title and tag == "a":
                    self._capture_title = False
                elif self._capture_snippet and tag == "td":
                    self.results.append(self._current_result)
                    self._current_result = None
                    self._capture_snippet = False

        query = urlencode({"q": search_string.strip()})
        request = Request(
            f"https://lite.duckduckgo.com/lite/?{query}",
            headers={"User-Agent": "Mozilla/5.0"},
        )

        try:
            with urlopen(request, timeout=15) as response:
                html = response.read().decode("utf-8", errors="replace")
        except Exception as error:
            return f"Error searching the internet: {error}"

        parser = SearchResultsParser()
        parser.feed(html)
        if not parser.results:
            return f"No search results found for: {search_string.strip()}"

        output = []
        for index, result in enumerate(
            parser.results[:MAX_SEARCH_RESULTS], start=1
        ):
            url = result["url"]
            parsed_url = urlparse(url)
            if parsed_url.netloc.endswith("duckduckgo.com"):
                redirect_url = parse_qs(parsed_url.query).get("uddg", [])
                if redirect_url:
                    url = unescape(unquote(redirect_url[0]))

            output.append(
                f"{index}. {result['title'].strip()}\n"
                f"   URL: {url}\n"
                f"   {result['snippet'].strip()}"
            )
        return "\n".join(output)[:MAX_SEARCH_OUTPUT_CHARS]

    def url_reader(self, url):
        """
        Read the HTML source of a website.

        Inputs:
            url: An HTTP or HTTPS URL to fetch.
        Output:
            The webpage's HTML source, truncated at
            MAX_WEB_CONTENT_CHARS when necessary.
            Returns an error message for invalid URLs or failed requests.
        """
        if not isinstance(url, str) or not url.strip():
            return "Error: url must be a non-empty string"

        parsed_url = urlparse(url.strip())
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            return "Error: url must be a valid HTTP or HTTPS URL"

        request = Request(
            url.strip(),
            headers={"User-Agent": "Mozilla/5.0 (compatible; CodingAgent/1.0)"},
        )

        try:
            ssl_context = ssl.create_default_context(
                cafile=certifi.where() if certifi else None
            )
            with urlopen(request, timeout=15, context=ssl_context) as response:
                content = response.read(MAX_WEB_CONTENT_CHARS + 1).decode(
                    response.headers.get_content_charset() or "utf-8",
                    errors="replace",
                )
        except Exception as error:
            return f"Error reading URL {url.strip()}: {error}"

        if len(content) > MAX_WEB_CONTENT_CHARS:
            return (
                content[:MAX_WEB_CONTENT_CHARS]
                + (
                    f"\n...URL content truncated at "
                    f"{MAX_WEB_CONTENT_CHARS} characters"
                )
            )
        return content

    def open_application(self, application, args=None):
        """
        Open a desktop application from any local filesystem location.

        Inputs:
            application: An executable name or absolute path to an application.
            args: Optional command-line arguments for the application.
        Output:
            A success message containing the process ID, or an error message
            when the application cannot be started.
        """
        if not isinstance(application, str) or not application.strip():
            return "Error: application must be a non-empty string"
        if args is None:
            args = []
        if not isinstance(args, list) or not all(
            isinstance(argument, str) for argument in args
        ):
            return "Error: args must be a list of strings"

        application = application.strip().strip('"')
        executable = self.find_application(application, return_error=False)

        if executable is None:
            return (
                f"Error: application not found: {application}. "
                "Provide its executable name or full path."
            )

        approval = self._approved("open an application", application)
        if approval is not True:
            return approval
        try:
            process = subprocess.Popen(
                [executable, *args],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            return f"Error opening application {application}: {error}"
        return f"Successfully opened {application} (process_id={process.pid})"

    def find_application(self, application, return_error=True):
        """
        Find an installed application executable.

        Inputs:
            application: An executable name, application name, or full path.
            return_error: Whether to return a formatted error instead of None.
        Output:
            The absolute executable path, or an error message/None when not
            found.
        """
        if not isinstance(application, str) or not application.strip():
            return "Error: application must be a non-empty string" if return_error else None

        application = application.strip().strip('"')
        executable = shutil.which(application)
        if executable is None and os.path.isfile(application):
            executable = os.path.abspath(application)

        if executable is None and os.name == "nt":
            executable_names = [
                application if application.lower().endswith(".exe")
                else f"{application}.exe"
            ]
            if application.lower() in {"android studio", "studio"}:
                executable_names = ["studio64.exe", "studio.exe"]

            roots = [
                os.environ.get("ProgramFiles"),
                os.environ.get("ProgramFiles(x86)"),
                os.environ.get("LOCALAPPDATA"),
            ]
            scanned_directories = 0
            for root in filter(None, roots):
                root_depth = root.rstrip(os.sep).count(os.sep)
                for current_root, directories, files in os.walk(root):
                    scanned_directories += 1
                    if (
                        scanned_directories > 5000
                        or current_root.rstrip(os.sep).count(os.sep) - root_depth >= 5
                    ):
                        directories[:] = []
                    if scanned_directories > 5000:
                        break
                    for executable_name in executable_names:
                        if executable_name.lower() in {
                            file.lower() for file in files
                        }:
                            executable = os.path.join(current_root, executable_name)
                            break
                    if executable is not None:
                        break
                if executable is not None:
                    break

        if executable is None and return_error:
            return f"Error: application not found: {application}"
        return executable

    def close_application(self, process_name):
        """
        Close desktop application processes by executable name.

        Inputs:
            process_name: The executable name, such as notepad.exe.
        Output:
            A success message when the process-close request is accepted, or
            an error message when the process name is invalid or unavailable.
        """
        if not isinstance(process_name, str) or not process_name.strip():
            return "Error: process_name must be a non-empty string"
        if os.name != "nt":
            return "Error: close_application is supported on Windows only"

        process_name = process_name.strip()
        approval = self._approved("close an application", process_name)
        if approval is not True:
            return approval
        if any(character in process_name for character in ('"', "/", "\\", ";")):
            return "Error: process_name must be an executable name"

        try:
            response = subprocess.run(
                ["taskkill", "/IM", process_name, "/T"],
                text=True,
                capture_output=True,
                timeout=15,
            )
        except OSError as error:
            return f"Error closing application {process_name}: {error}"

        output = (response.stdout + response.stderr).strip()
        if response.returncode != 0:
            return f"Error closing application {process_name}: {output}"
        return f"Successfully requested closure of {process_name}: {output}"