import os
import re
import tempfile
import shutil
import subprocess
import logging
from decimal import Decimal
from pathlib import Path
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden
from django.conf import settings
from gestion_depot.models import BonVente, ParametresEntreprise
from jinja2 import Environment, FileSystemLoader

logger = logging.getLogger(__name__)


def user_can_view_facture(user, bon):
    """Vérifie si l'utilisateur peut voir la facture d'un bon."""
    if user.is_superuser:
        return True
    if user.groups.filter(name__in=['Gérant', 'Admin']).exists():
        return True
    if user.groups.filter(name='Caissier').exists() and bon.vendeur == user:
        return True
    return False


LATEX_ESCAPES = {
    '\\': r'\textbackslash{}',
    '&': r'\&',
    '%': r'\%',
    '$': r'\$',
    '#': r'\#',
    '_': r'\_',
    '{': r'\{',
    '}': r'\}',
    '~': r'\textasciitilde{}',
    '^': r'\textasciicircum{}',
}
LATEX_ESCAPE_RE = re.compile('|'.join(re.escape(char) for char in LATEX_ESCAPES))


def latex_escape(text):
    """Échappe les caractères spéciaux LaTeX pour éviter les injections/cassures."""
    if text is None:
        return ""
    return LATEX_ESCAPE_RE.sub(lambda match: LATEX_ESCAPES[match.group(0)], str(text))


def format_decimal(value):
    return format(Decimal(value), '.2f')


def _lignes_facture(bon):
    """Calcule les lignes (valeurs brutes) et le total d'une facture."""
    total = Decimal('0')
    lignes = []
    for ligne in bon.lignes.all():
        prix_unitaire = ligne.produit.prix_vente_casier * ligne.fraction
        montant = prix_unitaire * ligne.quantite_casiers
        total += montant
        lignes.append({
            'quantite_casiers': ligne.quantite_casiers,
            'produit_nom': ligne.produit.nom,
            'fraction': ligne.fraction,
            'prix_unitaire': prix_unitaire,
            'montant': montant,
        })
    return lignes, total


def _chemin_image(fichier_field, defaut):
    """Retourne le chemin d'un fichier média (upload entreprise) sinon le défaut statique."""
    try:
        if fichier_field and getattr(fichier_field, 'path', None) and os.path.exists(fichier_field.path):
            return fichier_field.path
    except (ValueError, OSError):
        pass
    return defaut


@login_required
def generer_facture(request, id):
    bon = get_object_or_404(
        BonVente.objects.select_related('client', 'vendeur').prefetch_related('lignes__produit'),
        id=id,
    )

    if not user_can_view_facture(request.user, bon):
        return HttpResponseForbidden("Vous n'êtes pas autorisé à générer cette facture.")

    lignes, total_facture = _lignes_facture(bon)
    lignes_tex = [
        {
            'quantite_casiers': format_decimal(l['quantite_casiers']),
            'produit_nom': latex_escape(l['produit_nom']),
            'fraction_display': format_decimal(l['fraction']),
            'prix_unitaire': format_decimal(l['prix_unitaire']),
            'montant': format_decimal(l['montant']),
        }
        for l in lignes
    ]

    date_str = timezone.localtime().strftime("%d/%m/%Y à %Hh%M")

    template_dir = Path(settings.BASE_DIR) / 'gestion_depot' / 'templates'
    env = Environment(loader=FileSystemLoader(str(template_dir)))
    template = env.get_template('facture_jinja_template.tex')

    safe_bon = {
        'reference': latex_escape(bon.reference),
        'client_nom': latex_escape(bon.client.nom) if bon.client else 'Inconnu',
        'vendeur': latex_escape(bon.vendeur.username),
    }

    entreprise = ParametresEntreprise.get_singleton()
    safe_entreprise = {
        'nom': latex_escape(entreprise.nom),
        'sous_titre': latex_escape(entreprise.sous_titre),
        'description_lignes': [latex_escape(l) for l in entreprise.description_lignes()],
        'telephone': latex_escape(entreprise.telephone),
        'email': latex_escape(entreprise.email),
        'adresse': latex_escape(entreprise.adresse),
        'devise': latex_escape(entreprise.devise or 'F'),
    }

    latex_content = template.render(
        bon=safe_bon,
        lignes=lignes_tex,
        total_facture=format_decimal(total_facture),
        date_str=date_str,
        entreprise=safe_entreprise,
    )

    # Créer un dossier temporaire dans /app pour éviter les problèmes de permissions
    with tempfile.TemporaryDirectory() as tmp_dir:
        tex_path = os.path.join(tmp_dir, f"facture_{bon.id}.tex")
        pdf_path = os.path.join(tmp_dir, f"facture_{bon.id}.pdf")
        logo_src = _chemin_image(entreprise.logo, os.path.join(settings.BASE_DIR, 'static', 'images', 'logo.png'))
        logo_dst = os.path.join(tmp_dir, "logo.png")
        cachet_src = _chemin_image(entreprise.cachet, os.path.join(settings.BASE_DIR, 'static', 'images', 'cachet.jpeg'))
        cachet_dst = os.path.join(tmp_dir, "cachet.jpeg")

        # Écrire le .tex
        with open(tex_path, 'w', encoding='utf-8') as f:
            f.write(latex_content)

        # Copier le logo et le cachet
        if not os.path.exists(logo_src):
            logger.error("Logo introuvable pour la facture %s : %s", bon.reference, logo_src)
            return HttpResponse("Erreur de génération de la facture.", status=500)
        shutil.copy(logo_src, logo_dst)

        if not os.path.exists(cachet_src):
            logger.error("Cachet introuvable pour la facture %s : %s", bon.reference, cachet_src)
            return HttpResponse("Erreur de génération de la facture.", status=500)
        shutil.copy(cachet_src, cachet_dst)

        # Compiler LaTeX (deux passes : la seconde résout \pageref{LastPage} du pied de page)
        compile_cmd = ['pdflatex', '-interaction=nonstopmode', f"facture_{bon.id}.tex"]
        for _ in range(2):
            result = subprocess.run(
                compile_cmd,
                cwd=tmp_dir,
                capture_output=True,
                text=True,
                errors='replace',
            )

            if result.returncode != 0:
                log_path = os.path.join(tmp_dir, f"facture_{bon.id}.log")
                if os.path.exists(log_path):
                    try:
                        with open(log_path, 'r', encoding='utf-8', errors='replace') as f:
                            log_content = f.read()
                    except Exception:
                        with open(log_path, 'rb') as f:
                            log_content = f.read().decode('utf-8', errors='replace')
                    logger.error(
                        "Échec LaTeX pour la facture %s :\n%s",
                        bon.reference, log_content,
                    )
                else:
                    logger.error(
                        "Échec LaTeX pour la facture %s (aucun log).", bon.reference,
                    )
                return HttpResponse("Erreur de génération de la facture.", status=500)

        if not os.path.exists(pdf_path):
            logger.error("PDF non généré pour la facture %s.", bon.reference)
            return HttpResponse("Erreur de génération de la facture.", status=500)

        # Lire le PDF
        try:
            with open(pdf_path, 'rb') as f:
                pdf_data = f.read()
        except OSError:
            logger.exception("Erreur de lecture du PDF pour la facture %s.", bon.reference)
            return HttpResponse("Erreur de génération de la facture.", status=500)

        # Réponse HTTP
        response = HttpResponse(pdf_data, content_type='application/pdf')
        filename = f"facture_{bon.reference}.pdf"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        # Sauvegarder copie
        facture_dir = os.path.join(settings.MEDIA_ROOT, 'factures')
        os.makedirs(facture_dir, exist_ok=True)
        archive_filename = f"facture_{bon.reference}_{timezone.localtime().strftime('%Y%m%d_%H%M%S')}.pdf"
        archive_path = os.path.join(facture_dir, archive_filename)

        with open(archive_path, 'wb') as f:
            f.write(pdf_data)

        bon.facture_pdf = f"factures/{archive_filename}"
        bon.date_facture_generee = timezone.now()
        bon.save(update_fields=['facture_pdf', 'date_facture_generee'])

        return response


@login_required
def apercu_facture(request, id):
    """Aperçu HTML de la facture avant impression."""
    bon = get_object_or_404(
        BonVente.objects.select_related('client', 'vendeur').prefetch_related('lignes__produit'),
        id=id,
    )

    if not user_can_view_facture(request.user, bon):
        return HttpResponseForbidden("Vous n'êtes pas autorisé à consulter cette facture.")

    lignes, total = _lignes_facture(bon)

    return render(request, 'gestion_depot/apercu_facture.html', {
        'bon': bon,
        'lignes': lignes,
        'total_facture': total,
        'date_str': timezone.localtime().strftime("%d/%m/%Y"),
    })
