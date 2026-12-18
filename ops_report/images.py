from pathlib import Path

from ops_report.validation import FOTO


class ImagemInvalida(Exception):
    """A imagem não pode ser usada; a mensagem é o motivo da rejeição."""


def resolver_caminho(pasta: Path, nome: str) -> Path:
    """Devolve o caminho real da foto, garantido dentro da pasta de imagens.

    O nome passa pela mesma regex do CSV, e o resolve() segue links simbólicos:
    um link que aponte para fora da pasta também é recusado.
    """
    if not FOTO.fullmatch(nome):
        raise ImagemInvalida("nome inválido")
    base = pasta.resolve()
    caminho = (base / nome).resolve()
    if not caminho.is_relative_to(base):
        raise ImagemInvalida("caminho fora da pasta de imagens")
    if not caminho.is_file():
        raise ImagemInvalida("arquivo não encontrado")
    return caminho
