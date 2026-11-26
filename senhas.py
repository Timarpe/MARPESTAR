"""Hash de senhas (PBKDF2-SHA256) usado pelos clientes e pelo administrador.

Para gerar o hash da senha do administrador (vai em [admin] senha_hash no secrets.toml):
    python senhas.py
Obs.: se a senha já foi redefinida pela tela "Redefinir senha", ela fica em .streamlit/admin_senha.hash
e tem prioridade; apague esse arquivo para voltar a usar o senha_hash do secrets.toml.
"""
import base64
import getpass
import hashlib
import hmac
import secrets

PBKDF2_ITERACOES = 310_000


def gerar_hash_senha(senha: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), salt, PBKDF2_ITERACOES)
    return "pbkdf2_sha256${}${}${}".format(
        PBKDF2_ITERACOES, base64.b64encode(salt).decode(), base64.b64encode(dk).decode()
    )


def conferir_senha(senha: str, armazenado: str) -> bool:
    try:
        _, iteracoes, salt, hash_ = armazenado.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), base64.b64decode(salt), int(iteracoes))
        return hmac.compare_digest(dk, base64.b64decode(hash_))
    except (ValueError, TypeError, AttributeError):
        return False


if __name__ == "__main__":
    senha = getpass.getpass("Nova senha do administrador: ")
    if senha != getpass.getpass("Repita a senha: "):
        raise SystemExit("As senhas não conferem.")
    print(f'\nsenha_hash = "{gerar_hash_senha(senha)}"')
