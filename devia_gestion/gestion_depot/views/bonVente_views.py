import json
from decimal import Decimal, InvalidOperation
import re
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.db import transaction
from django.db.models import Sum, Case, When, F, FloatField
from django.contrib.auth.models import User
from datetime import datetime

from gestion_depot.models import BonVente, Client, LigneVente, Produit, Mouvement
from gestion_depot.models.userActionLog import UserActionLog
from gestion_depot.models.produit import CATEGORIES_AVEC_CASIERS
from gestion_depot.views.casier_views import produit_casier_du_bon
from gestion_depot.decorators import group_required


def _purge_texte(value):
    """Supprime les balises HTML et les caractères de contrôle."""
    if not value:
        return value
    value = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', value)
    value = re.sub(r'<\s*/?\s*[a-zA-Z][^>]*>', '', value)
    return value.strip()


FRACTION_MIN = Decimal('0.25')
FRACTION_MAX = Decimal('9.99')
QUANTITE_MAX = Decimal('999.99')
CLIENT_NOM_MAX = 100
MAX_LIGNES = 200
TYPES_PAIEMENT_VALIDES = {'especes', 'credit'}


def stocks_disponibles(produits):
    """Retourne un dict {id_produit: stock} pour les produits donnés (1 requête)."""
    ids = [p.id for p in produits]
    rows = Produit.objects.filter(id__in=ids).annotate(
        stock=Sum(
            Case(
                When(mouvement__type_mouvement='entree', then=F('mouvement__quantite_casiers')),
                When(mouvement__type_mouvement='sortie', then=-F('mouvement__quantite_casiers')),
                default=0,
                output_field=FloatField(),
            )
        )
    ).values_list('id', 'stock')
    return {pid: (stock or 0) for pid, stock in rows}


@group_required('Caissier', 'Gérant', 'Admin')
def creer_bon_vente(request):
    if request.method == 'POST':
        client_nom = _purge_texte(request.POST.get('client_nom') or '')
        type_paiement = request.POST.get('type_paiement')

        produits = request.POST.getlist('produit')
        fractions = request.POST.getlist('fraction')
        quantites = request.POST.getlist('quantite')
        modeles = request.POST.getlist('modele')

        # Vérifier que les listes ne sont pas vides et cohérentes
        if not produits or not all(quantites):
            messages.error(request, "Veuillez remplir tous les champs du formulaire.")
            return redirect('gestion_depot:creer_bon_vente')

        if not (len(produits) == len(fractions) == len(quantites)):
            messages.error(request, "Données du formulaire incohérentes. Veuillez réessayer.")
            return redirect('gestion_depot:creer_bon_vente')

        if len(produits) > MAX_LIGNES:
            messages.error(request, f"Un bon ne peut pas contenir plus de {MAX_LIGNES} lignes.")
            return redirect('gestion_depot:creer_bon_vente')

        if not client_nom:
            messages.error(request, "Le nom du client est obligatoire.")
            return redirect('gestion_depot:creer_bon_vente')

        if len(client_nom) > CLIENT_NOM_MAX:
            messages.error(
                request,
                f"Le nom du client est trop long ({CLIENT_NOM_MAX} caractères maximum).",
            )
            return redirect('gestion_depot:creer_bon_vente')

        if type_paiement not in TYPES_PAIEMENT_VALIDES:
            messages.error(request, "Type de paiement invalide.")
            return redirect('gestion_depot:creer_bon_vente')

        # Convertir et valider les données
        try:
            produit_ids = [int(p) for p in produits]
            quantites_dec = [Decimal(q) for q in quantites]
            fractions_dec = [Decimal(f) for f in fractions]
        except (ValueError, TypeError, InvalidOperation):
            messages.error(request, "Données de quantité ou fraction invalides.")
            return redirect('gestion_depot:creer_bon_vente')

        for f in fractions_dec:
            if not f.is_finite() or not (FRACTION_MIN <= f <= FRACTION_MAX):
                messages.error(request, f"Fraction invalide. Valeur comprise entre {FRACTION_MIN} et {FRACTION_MAX}.")
                return redirect('gestion_depot:creer_bon_vente')

        for q in quantites_dec:
            if not q.is_finite() or q <= 0 or q > QUANTITE_MAX:
                messages.error(request, f"Quantité invalide. Valeur comprise entre 0 et {QUANTITE_MAX}.")
                return redirect('gestion_depot:creer_bon_vente')

        # Récupérer les produits en une seule requête
        produits_dict = Produit.objects.in_bulk(produit_ids)
        stocks = stocks_disponibles(produits_dict.values())

        # Vérifier les droits de l'utilisateur (admin ou gérant ?)
        is_admin_or_gestionnaire = request.user.is_superuser or request.user.groups.filter(
            name__in=['Admin', 'Gérant']
        ).exists()

        # Vérifier les quantités et agréger la demande par produit : un même
        # produit peut apparaître sur plusieurs lignes du bon.
        demandes = {}
        for p_id, f, q in zip(produit_ids, fractions_dec, quantites_dec):
            prod = produits_dict.get(p_id)
            if not prod:
                messages.error(request, "Produit introuvable.")
                return redirect('gestion_depot:creer_bon_vente')

            quantite_totale = f * q

            if quantite_totale <= 0:
                messages.error(
                    request,
                    f"La quantité saisie pour {prod.nom} est invalide (fraction : {f}, casiers : {q})."
                )
                return redirect('gestion_depot:creer_bon_vente')

            demandes[p_id] = demandes.get(p_id, Decimal('0')) + quantite_totale

        # Vérification du stock ET du seuil sur la quantité cumulée
        for p_id, quantite_totale in demandes.items():
            prod = produits_dict[p_id]
            stock = stocks.get(p_id, 0)

            # Stock insuffisant → bloquer pour tous
            if quantite_totale > stock:
                messages.error(
                    request,
                    f"Stock insuffisant pour {prod.nom}. Disponible : {stock}, demandé : {quantite_totale:.2f}"
                )
                return redirect('gestion_depot:creer_bon_vente')

            # Quantité ≥ seuil → autorisé uniquement à admin/gérant
            if quantite_totale >= prod.seuil_alerte and not is_admin_or_gestionnaire:
                messages.warning(
                    request,
                    f"La quantité demandée pour {prod.nom} ({quantite_totale:.2f}) atteint ou dépasse le seuil ({prod.seuil_alerte}). "
                    "Seul un admin ou un gérant peut effectuer cette vente."
                )
                return redirect('gestion_depot:creer_bon_vente')

        # Tout est OK → Créer le client
        with transaction.atomic():
            client_obj, _ = Client.objects.get_or_create(nom=client_nom)

            # Créer le bon de vente (statut 'en_cours', validé ensuite)
            bon = BonVente.objects.create(
                client=client_obj,
                type_paiement=type_paiement,
                vendeur=request.user,
                statut='en_cours',
            )

            # Créer les lignes de vente
            lignes = []
            for i, p_id in enumerate(produit_ids):
                prod = produits_dict.get(p_id)
                if not prod:
                    continue
                if prod.categorie in CATEGORIES_AVEC_CASIERS:
                    modele_submis = modeles[i] if i < len(modeles) else ''
                    modele = modele_submis if modele_submis in prod.modeles_possibles() else prod.modele_par_defaut()
                else:
                    modele = None
                lignes.append(
                    LigneVente(
                        bon=bon,
                        produit=prod,
                        fraction=fractions_dec[i],
                        quantite_casiers=quantites_dec[i],
                        modele=modele,
                    )
                )
            LigneVente.objects.bulk_create(lignes)

        UserActionLog.log_action(
            request.user, 'création_vente', module='ventes',
            details=f"Création du bon de vente {bon.reference} pour {client_obj.nom} "
                    f"({type_paiement}, {len(lignes)} ligne(s))",
            target_user=request.user, request=request,
        )
        messages.success(request, f"Bon de vente {bon.reference} créé avec succès !")
        return redirect('gestion_depot:liste_bons_vente')

    # GET request
    produits = Produit.objects.annotate(
        stock_actuel=Sum(
            Case(
                When(mouvement__type_mouvement='entree', then=F('mouvement__quantite_casiers')),
                When(mouvement__type_mouvement='sortie', then=-F('mouvement__quantite_casiers')),
                default=0,
                output_field=FloatField(),
            )
        )
    )
    produits_list = []
    for p in produits:
        produits_list.append({
            'id': p.id,
            'nom': p.nom,
            'prix': float(p.prix_vente_casier),
            'stock': round(float(p.stock_actuel or 0), 2),
            'casier': p.casier_contenu,
            'tracked': 1 if p.categorie in CATEGORIES_AVEC_CASIERS else 0,
            'modeles_json': json.dumps(p.modeles_possibles()) if p.categorie in CATEGORIES_AVEC_CASIERS else '[]',
            'modele_defaut': p.modele_par_defaut() if p.categorie in CATEGORIES_AVEC_CASIERS else '',
            'libelle': p.libelle_modele,
        })
    return render(request, 'gestion_depot/creer_bon_vente.html', {'produits_list': produits_list})


def user_can_manage_bon(user, bon):
    """Vérifie si l'utilisateur peut gérer ce bon de vente."""
    if user.is_superuser:
        return True
    if user.groups.filter(name__in=['Gérant', 'Admin']).exists():
        return True
    if user.groups.filter(name='Caissier').exists() and bon.vendeur == user:
        return True
    return False


@login_required
@require_POST
@transaction.atomic
def valider_bon_vente(request, id):
    bon = get_object_or_404(BonVente, id=id)

    if not user_can_manage_bon(request.user, bon):
        messages.error(request, "Vous n'êtes pas autorisé à valider cette vente.")
        return redirect('gestion_depot:liste_bons_vente')

    if bon.statut == 'en_cours':
        # Vérifier à nouveau le stock (au cas où changé entre-temps), en
        # cumulant les lignes portant sur le même produit.
        lignes_bon = list(bon.lignes.select_related('produit'))
        demandes = {}
        produits = {}
        for ligne in lignes_bon:
            produits[ligne.produit_id] = ligne.produit
            demandes[ligne.produit_id] = demandes.get(ligne.produit_id, Decimal('0')) + (
                ligne.fraction * ligne.quantite_casiers
            )
        for produit_id, quantite_totale in demandes.items():
            produit = produits[produit_id]
            if produit.stock_disponible() < quantite_totale:
                messages.error(request, f"Stock insuffisant pour {produit.nom} au moment de la validation.")
                return redirect('gestion_depot:liste_bons_vente')

        # Créer les mouvements de sortie
        for ligne in lignes_bon:
            Mouvement.objects.create(
                produit=ligne.produit,
                type_mouvement='sortie',
                quantite_casiers=ligne.fraction * ligne.quantite_casiers,
                utilisateur=request.user,
                ligne_vente=ligne,
            )
        bon.statut = 'valide'
        bon.save(update_fields=['statut'])
        UserActionLog.log_action(
            request.user, 'validation_vente', module='ventes',
            details=f"Validation du bon de vente {bon.reference}", request=request,
        )
        messages.success(request, f"Le bon de vente {bon.reference} a été validé.")
    elif bon.statut == 'valide':
        messages.warning(request, "Ce bon est déjà validé.")
    else:
        messages.error(request, "Ce bon a été annulé et ne peut plus être validé.")

    return redirect('gestion_depot:liste_bons_vente')


@login_required
@require_POST
@transaction.atomic
def annuler_bon_vente(request, id):
    bon = get_object_or_404(BonVente, id=id)

    if not user_can_manage_bon(request.user, bon):
        messages.error(request, "Vous n'êtes pas autorisé à annuler cette vente.")
        return redirect('gestion_depot:liste_bons_vente')

    if bon.statut == 'valide':
        motif = (request.POST.get('motif_annulation') or '').strip()
        if not motif:
            messages.error(request, "Le motif d'annulation est obligatoire.")
            return redirect('gestion_depot:liste_bons_vente')
        if len(motif) > 1000:
            messages.error(request, "Le motif d'annulation est trop long (1000 caractères maximum).")
            return redirect('gestion_depot:liste_bons_vente')
        motif = motif[:1000]
        # Créer des mouvements inverses (entrée)
        for ligne in bon.lignes.select_related('produit'):
            Mouvement.objects.create(
                produit=ligne.produit,
                type_mouvement='entree',
                quantite_casiers=ligne.fraction * ligne.quantite_casiers,
                utilisateur=request.user,
                fournisseur=None,
            )
        bon.statut = 'annule'
        bon.motif_annulation = motif
        bon.save(update_fields=['statut', 'motif_annulation'])
        UserActionLog.log_action(
            request.user, 'annulation_vente', module='ventes',
            details=f"Annulation du bon de vente {bon.reference} — motif : {motif}", request=request,
        )
        messages.success(request, f"Le bon de vente {bon.reference} a été annulé et le stock restauré.")
    else:
        messages.warning(request, "Ce bon n’est pas encore validé ou est déjà annulé.")

    return redirect('gestion_depot:liste_bons_vente')


@group_required('Caissier', 'Gérant', 'Admin')
def liste_bons_vente(request):
    # Un caissier ne voit que ses propres ventes, sauf s'il a aussi un rôle
    # supérieur (Gérant/Admin) ou est superutilisateur.
    est_privilegie = request.user.is_superuser or request.user.groups.filter(
        name__in=['Gérant', 'Admin']
    ).exists()
    is_caissier = (
        request.user.groups.filter(name='Caissier').exists()
        and not est_privilegie
    )

    if is_caissier:
        bons = BonVente.objects.filter(vendeur=request.user)
    else:
        bons = BonVente.objects.all()

    # Filtres (ne s'appliquent qu'aux données déjà filtrées)
    statut = request.GET.get('statut')
    vendeur_id = request.GET.get('vendeur') if not is_caissier else None
    date_debut = request.GET.get('date_debut')
    date_fin = request.GET.get('date_fin')

    if statut:
        bons = bons.filter(statut=statut)
    if vendeur_id and not is_caissier:  # Un caissier ne peut pas filtrer par vendeur
        bons = bons.filter(vendeur_id=vendeur_id)
    if date_debut:
        try:
            date_debut_obj = datetime.strptime(date_debut, '%Y-%m-%d').date()
            bons = bons.filter(date_vente__date__gte=date_debut_obj)
        except (ValueError, TypeError):
            pass
    if date_fin:
        try:
            date_fin_obj = datetime.strptime(date_fin, '%Y-%m-%d').date()
            bons = bons.filter(date_vente__date__lte=date_fin_obj)
        except (ValueError, TypeError):
            pass

    bons = bons.select_related('client', 'vendeur').annotate(
        montant_total=Sum(
            F('lignes__produit__prix_vente_casier') * F('lignes__fraction') * F('lignes__quantite_casiers'),
            output_field=FloatField(),
        )
    ).order_by('-date_vente')

    vendeurs = User.objects.all()

    return render(request, 'gestion_depot/liste_bons_vente.html', {
        'bons': bons,
        'vendeurs': vendeurs,
        'statut_filter': statut,
        'vendeur_filter': vendeur_id,
        'date_debut': date_debut,
        'date_fin': date_fin,
        'is_caissier': is_caissier,
    })


@group_required('Caissier', 'Gérant', 'Admin')
def detail_bon_vente(request, id):
    bon = get_object_or_404(
        BonVente.objects.select_related('client', 'vendeur').prefetch_related('lignes__produit'),
        id=id,
    )

    if not user_can_manage_bon(request.user, bon):
        messages.error(request, "Vous n'êtes pas autorisé à consulter cette vente.")
        return redirect('gestion_depot:liste_bons_vente')

    return render(request, 'gestion_depot/detail_bon_vente.html', {
        'bon': bon,
        'produit_casier': produit_casier_du_bon(bon),
    })
