"""pytest plugin: click.Duration gives a wrong number for every text. Tests that check its values must fail."""
def pytest_configure(config):
    import click
    real = click.Duration.convert
    def convert(self, value, param, ctx):
        got = real(self, value, param, ctx)
        return got + 1 if isinstance(value, str) else got
    click.Duration.convert = convert
