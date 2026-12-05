from proxmox import cli


def test_main_prints_greeting(capsys):
    cli.main()

    assert capsys.readouterr().out == "Hello, World\n"
