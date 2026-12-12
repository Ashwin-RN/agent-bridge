"""pytest plugin: click.Duration accepts any text. Tests that check its refusals must fail."""
def pytest_configure(config):
    import click
    real = click.Duration.convert
    def convert(self, value, param, ctx):
        try:
            return real(self, value, param, ctx)
        except click.BadParameter:
            return 0
    click.Duration.convert = convert
