from rest_framework import serializers
from .models import Paiement, Recu
from locataires.models import Locataire
from locations.models import DemandeUnite

class PaiementSerializer(serializers.ModelSerializer):
    locataire_nom = serializers.CharField(source='locataire.get_full_name', read_only=True)
    proprietaire_nom = serializers.CharField(source='proprietaire.get_full_name', read_only=True)
    unite_nom = serializers.CharField(source='unite.nom', read_only=True)
    unite_photo = serializers.SerializerMethodField()  # ⭐ AJOUTER

    class Meta:
        model = Paiement
        fields = [
            'id', 'locataire', 'locataire_nom', 'proprietaire', 'proprietaire_nom',
            'unite', 'unite_nom', 'unite_photo',  # ⭐ AJOUTER
            'demande', 'type_paiement', 'mode_paiement', 'montant', 'numero_paiement',
            'statut', 'periode_debut', 'periode_fin', 'date_paiement', 'date_confirmation'
        ]
        read_only_fields = ['statut', 'date_paiement', 'date_confirmation']

    def get_unite_photo(self, obj):
        """Retourne l'URL de la première photo de l'unité (ou None)"""
        unite = obj.unite
        if unite and hasattr(unite, 'photos') and unite.photos.exists():
            première_photo = unite.photos.first()
            return première_photo.image.url if première_photo.image else None
        return None

class PaiementCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Paiement
        fields = [
            'unite', 'type_paiement', 'mode_paiement', 'montant',
            'numero_paiement', 'periode_debut', 'periode_fin'
        ]

    def validate(self, attrs):
        request = self.context.get('request')
        user = request.user
        
        # Vérifier que seul un locataire peut faire un paiement
        if user.role != 'locataire':
            raise serializers.ValidationError("Seuls les locataires peuvent effectuer un paiement.")

        unite = attrs['unite']
        type_paiement = attrs.get('type_paiement')
        
        # ⭐ LOGIQUE DIFFÉRENTE SELON LE TYPE DE PAIEMENT ⭐
        
        if type_paiement == 'avance':
            # Pour l'avance : unité doit être libre ou réservée
            if unite.statut not in ['libre', 'reserve']:
                raise serializers.ValidationError("Cette unité n'est pas disponible pour un paiement d'avance.")
            
            # Vérifier qu'il n'y a pas déjà un paiement en attente
            if Paiement.objects.filter(
                unite=unite, 
                locataire=user, 
                statut='en_attente'
            ).exists():
                raise serializers.ValidationError("Vous avez déjà un paiement en attente pour cette unité.")
        
        elif type_paiement == 'loyer':
            # ⭐ POUR LE LOYER : vérifier que le locataire est bien le locataire actuel de l'unité ⭐
            locataire_actuel = Locataire.objects.filter(
                unite=unite,
                utilisateur=user,
                est_actif=True
            ).exists()
            
            if not locataire_actuel:
                raise serializers.ValidationError(
                    "Vous n'êtes pas le locataire de cette unité. Vous ne pouvez pas payer le loyer."
                )
            
            # Vérifier qu'il n'y a pas déjà un paiement de loyer pour la période
            if Paiement.objects.filter(
                unite=unite,
                locataire=user,
                type_paiement='loyer',
                statut='valide',
                periode_debut=attrs.get('periode_debut'),
                periode_fin=attrs.get('periode_fin')
            ).exists():
                raise serializers.ValidationError("Vous avez déjà payé le loyer pour cette période.")

        return attrs

    def create(self, validated_data):
        request = self.context.get('request')
        user = request.user
        unite = validated_data.pop('unite')
        mode_paiement = validated_data.get('mode_paiement')
        
        # Pour les espèces, statut = 'en_attente' ; pour les mobiles, statut = 'valide'
        if mode_paiement == 'especes':
            statut = 'en_attente'
        else:
            statut = 'valide'
        
        paiement = Paiement.objects.create(
            locataire=user,
            proprietaire=unite.proprietaire,
            unite=unite,
            statut=statut,
            **validated_data
        )
        
        # Générer le reçu uniquement pour les paiements mobiles
        if mode_paiement != 'especes':
            paiement.confirmer()
        
        return paiement


class RecuSerializer(serializers.ModelSerializer):
    class Meta:
        model = Recu
        fields = [
            'id', 'paiement', 'numero_recu', 'contenu',
            'fichier_pdf', 'date_generation', 'nombre_telechargements'
        ]
        read_only_fields = ['numero_recu', 'contenu', 'date_generation', 'nombre_telechargements']