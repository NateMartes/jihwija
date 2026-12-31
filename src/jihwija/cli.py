import click

from jihwija.commands.add import add
from jihwija.commands.init import init
from jihwija.commands.install import install
from jihwija.commands.remove import remove
from jihwija.commands.uninstall import uninstall
from jihwija.lib.io.logging import configure_logging

__version__ = "0.2.1"  # x-release-please-version


@click.group(invoke_without_command=True, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "-V", "--version", message="%(prog)s %(version)s")
@click.option("-d", "--debug", is_flag=True, help="Show diagnostic details and progress on stderr.")
@click.option("-v", "--verbose", is_flag=True, help="Show additional progress on stderr.")
@click.pass_context
def main(ctx: click.Context, debug: bool, verbose: bool) -> None:
    """Thin Client CLI for Managing Kubernetes Services"""

    logger = ctx.with_resource(configure_logging(debug=debug, verbose=verbose))
    ctx.ensure_object(dict).update(debug=debug, verbose=verbose, logger=logger)

    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


main.add_command(init)
main.add_command(install)
main.add_command(uninstall)
main.add_command(add)
main.add_command(remove)


if __name__ == "__main__":
    main()
