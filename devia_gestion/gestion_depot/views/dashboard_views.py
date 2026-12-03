from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Case, DecimalField, F, FloatField, Sum, When
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.utils import timezone

from gestion_depot.models import BonVente, CasierEmporte, LigneVente, Produit
from gestion_depot.models.casier_emporte import DELAI_RETOUR_JOURS

MOIS_COURTS = (
    'janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin',
    'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.',
)
LIBELLES_CATEGORIES = dict(Produit.CATEGORIE_CHOICES)


def _expr_chiffre_affaires():
    return F('produit__prix_vente_casier') * F('fraction') * F('quantite_casiers')


def _total_chiffre_affaires(lignes):
    total = lignes.aggregate(
        total=Sum(_expr_chiffre_affaires(), output_field=DecimalField(max_digits=14, decimal_places=2))
    )['total']
    return total or Decimal('0')


def _camembert_categories(lignes):
    totaux = {
        ligne['produit__categorie']: float(ligne['total'] or 0)
        for ligne in lignes.values('produit__categorie').annotate(
            total=Sum(_expr_chiffre_affaires(), output_field=DecimalField(max_digits=14, decimal_places=2))
        )
        if ligne['produit__categorie']
    }
    elements = sorted(totaux.items(), key=lambda item: item[1], reverse=True)
    return {
        'labels': [LIBELLES_CATEGORIES.get(categorie, categorie) for categorie, _ in elements],
        'data': [round(montant, 2) for _, montant in elements],
    }


@login_required
def dashboard(request):
    user = request.user
    groupes = set(user.groups.values_list('name', flat=True))
    is_caissier = 'Caissier' in groupes
    is_gerant = 'Gérant' in groupes or user.is_staff
    peut_voir_ventes = is_caissier or is_gerant or 'Admin' in groupes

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

    # Liste des produits disponibles (tous les rôles peuvent voir)
    produits_disponibles = [p for p in produits if (p.stock_actuel or 0) > 0]

    ventes_recentes = BonVente.objects.filter(statut='valide') \
        .select_related('client') \
        .order_by('-date_vente')[:10] \
        if peut_voir_ventes else None

    produits_en_alerte = [p for p in produits if (p.stock_actuel or 0) <= p.seuil_alerte] \
        if 'Gérant' in groupes or 'Admin' in groupes or user.is_staff else None

    casiers_en_retard = CasierEmporte.objects.filter(
        nombre_casiers__gt=F('nombre_rendus'),
        date_emport__lt=timezone.now() - timedelta(days=DELAI_RETOUR_JOURS),
    ).count() if peut_voir_ventes else None

    aujourdhui = timezone.localdate()
    debut_7j = aujourdhui - timedelta(days=6)
    debut_30j = aujourdhui - timedelta(days=29)
    ca_7j = 0.0
    ca_30j = 0.0
    nombre_ventes_7j = 0
    ticket_moyen = 0.0
    ventes_par_jour = {'labels': [], 'data': []}
    ventes_par_categorie = {'labels': [], 'data': []}
    top_produits = {'labels': [], 'data': []}

    if peut_voir_ventes:
        lignes_7j = LigneVente.objects.filter(
            bon__statut='valide', bon__date_vente__date__gte=debut_7j,
        )
        par_jour = {
            ligne['jour']: float(ligne['total'] or 0)
            for ligne in lignes_7j.annotate(jour=TruncDate('bon__date_vente'))
            .values('jour')
            .annotate(total=Sum(_expr_chiffre_affaires(), output_field=DecimalField(max_digits=14, decimal_places=2)))
        }
        for decalage in range(6, -1, -1):
            jour = aujourdhui - timedelta(days=decalage)
            ventes_par_jour['labels'].append(f"{jour.day:02d} {MOIS_COURTS[jour.month - 1]}")
            ventes_par_jour['data'].append(round(par_jour.get(jour, 0), 2))
        ca_7j = round(sum(ventes_par_jour['data']), 2)
        nombre_ventes_7j = BonVente.objects.filter(
            statut='valide', date_vente__date__gte=debut_7j,
        ).count()
        ticket_moyen = round(ca_7j / nombre_ventes_7j, 2) if nombre_ventes_7j else 0.0

        lignes_30j = LigneVente.objects.filter(
            bon__statut='valide', bon__date_vente__date__gte=debut_30j,
        )
        ca_30j = float(_total_chiffre_affaires(lignes_30j))
        ventes_par_categorie = _camembert_categories(lignes_30j)
        meilleures_ventes = list(
            lignes_30j.values('produit__nom')
            .annotate(total=Sum(_expr_chiffre_affaires(), output_field=DecimalField(max_digits=14, decimal_places=2)))
            .order_by('-total')[:5]
        )
        top_produits = {
            'labels': [
                nom[:22] + ('…' if len(nom) > 22 else '')
                for nom in (ligne['produit__nom'] or '-' for ligne in meilleures_ventes)
            ],
            'data': [round(float(ligne['total'] or 0), 2) for ligne in meilleures_ventes],
        }

    stock_par_categorie = {}
    valeur_stock = 0.0
    for produit in produits:
        stock = float(produit.stock_actuel or 0)
        valeur_stock += stock * float(produit.prix_achat_casier or 0)
        if stock > 0:
            categorie = produit.categorie
            stock_par_categorie[categorie] = stock_par_categorie.get(categorie, 0.0) + stock
    elements_stock = sorted(stock_par_categorie.items(), key=lambda item: item[1], reverse=True)
    stock_par_categorie_graph = {
        'labels': [LIBELLES_CATEGORIES.get(categorie, categorie) for categorie, _ in elements_stock],
        'data': [round(quantite, 2) for _, quantite in elements_stock],
    }

    context = {
        'produits_disponibles': produits_disponibles,
        'ventes_recentes': ventes_recentes,
        'produits_en_alerte': produits_en_alerte,
        'casiers_en_retard': casiers_en_retard,
        'is_caissier': is_caissier,
        'is_gerant': is_gerant,
        'peut_voir_ventes': peut_voir_ventes,
        'ca_7j': ca_7j,
        'ca_30j': ca_30j,
        'nombre_ventes_7j': nombre_ventes_7j,
        'ticket_moyen': ticket_moyen,
        'valeur_stock': round(valeur_stock, 2),
        'ventes_par_jour': ventes_par_jour,
        'ventes_par_categorie': ventes_par_categorie,
        'stock_par_categorie': stock_par_categorie_graph,
        'top_produits': top_produits,
    }

    return render(request, 'gestion_depot/dashboard.html', context)
