# gestion_depot/media_access.py
"""Contrôle d'accès aux fichiers servis depuis MEDIA_ROOT."""
from pathlib import PurePosixPath

from django.db.models import Q

from gestion_depot.models import BonVente, ParametresEntreprise, ProfilUtilisateur


def _chemin_relatif(path):
    return str(PurePosixPath(str(path).replace('\\', '/'))).lstrip('./')


def est_fond_login_public(full_path, media_root):
    """Autorise l'accès anonyme uniquement à l'image de fond de la page de connexion."""
    entreprise = ParametresEntreprise.get_singleton()
    fond = entreprise.fond_login
    if not fond:
        return False
    try:
        fond_path = (media_root / fond.name).resolve()
    except (ValueError, OSError):
        return False
    return full_path == fond_path


def _est_admin(user):
    return user.is_superuser or user.groups.filter(name='Admin').exists()


def _est_gerant_ou_admin(user):
    return user.is_superuser or user.groups.filter(name__in=['Gérant', 'Admin']).exists()


def peut_acceder_media(user, path):
    """Indique si `user` peut consulter le fichier média `path` (relatif à MEDIA_ROOT)."""
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True

    rel = _chemin_relatif(path)
    parts = PurePosixPath(rel).parts
    dossier = parts[0] if parts else ''

    if dossier == 'entreprise':
        return True

    if dossier == 'photos':
        if _est_gerant_ou_admin(user):
            return True
        return ProfilUtilisateur.objects.filter(user=user, photo=rel).exists()

    if dossier == 'cartes_id':
        if _est_admin(user):
            return True
        return ProfilUtilisateur.objects.filter(user=user).filter(
            Q(carte_id_recto=rel) | Q(carte_id_verso=rel)
        ).exists()

    if dossier == 'factures':
        if _est_gerant_ou_admin(user):
            return True
        bon = BonVente.objects.filter(facture_pdf=rel).only('vendeur_id').first()
        return bool(bon and bon.vendeur_id == user.id)

    if dossier == 'rapports':
        return _est_gerant_ou_admin(user)

    return False
