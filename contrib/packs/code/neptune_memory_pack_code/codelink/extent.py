"""Exact source extent of a declaration, from the tree-sitter grammars graphify installs."""
import importlib

# extension -> (module, language function)
GRAMMARS = {
    ".py": ("tree_sitter_python", "language"), ".swift": ("tree_sitter_swift", "language"),
    ".ts": ("tree_sitter_typescript", "language_typescript"), ".tsx": ("tree_sitter_typescript", "language_tsx"),
    ".js": ("tree_sitter_javascript", "language"), ".jsx": ("tree_sitter_javascript", "language"),
    ".mjs": ("tree_sitter_javascript", "language"), ".cjs": ("tree_sitter_javascript", "language"),
    ".sh": ("tree_sitter_bash", "language"), ".bash": ("tree_sitter_bash", "language"),
    ".cs": ("tree_sitter_c_sharp", "language"), ".go": ("tree_sitter_go", "language"),
    ".rs": ("tree_sitter_rust", "language"), ".java": ("tree_sitter_java", "language"),
    ".kt": ("tree_sitter_kotlin", "language"), ".rb": ("tree_sitter_ruby", "language"),
    ".c": ("tree_sitter_c", "language"), ".h": ("tree_sitter_c", "language"),
    ".cpp": ("tree_sitter_cpp", "language"), ".hpp": ("tree_sitter_cpp", "language"),
    ".m": ("tree_sitter_objc", "language"), ".php": ("tree_sitter_php", "language_php"),
    ".lua": ("tree_sitter_lua", "language"), ".scala": ("tree_sitter_scala", "language"),
    ".sql": ("tree_sitter_sql", "language"),
}
_parsers = {}


def parser_for(ext):
    """A tree-sitter parser for the extension, or None when no grammar is installed."""
    if ext not in _parsers:
        p = None
        spec = GRAMMARS.get(ext)
        if spec:
            try:
                from tree_sitter import Language, Parser
                p = Parser(Language(getattr(importlib.import_module(spec[0]), spec[1])()))
            except Exception:  # noqa: BLE001 - a missing or mismatched grammar means approximate extents
                p = None
        _parsers[ext] = p
    return _parsers[ext]


def row_extents(parser, raw):
    """Map 1-based start line -> 1-based end line of the largest syntax node that starts on that line.

    A declaration is the outermost node beginning on its line: its parents begin earlier (or are the
    whole file, which is left out), its children are smaller.
    """
    tree = parser.parse(raw)
    out = {}
    stack = list(tree.root_node.children)
    while stack:
        n = stack.pop()
        row, end = n.start_point[0] + 1, n.end_point[0] + 1
        if n.end_point[1] == 0 and end > row:
            end -= 1                      # a node ending at column 0 does not include that line
        if n.is_named and end > out.get(row, 0):
            out[row] = end
        stack.extend(n.children)
    return out
