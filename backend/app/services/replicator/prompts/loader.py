"""Jinja2 template loader for prompt templates."""
import os

from jinja2 import Environment, FileSystemLoader

_TEMPLATE_DIR = os.path.dirname(__file__)
_env = Environment(
    loader=FileSystemLoader(_TEMPLATE_DIR),
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_prompt(template_name: str, **kwargs) -> str:
    """Render a Jinja2 template and return the result as a string.

    Args:
        template_name: Name of the .j2 template file.
        **kwargs: Variables to pass into the template.

    Returns:
        Rendered template string.
    """
    template = _env.get_template(template_name)
    return template.render(**kwargs)
