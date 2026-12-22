from rest_framework import serializers
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from .utils import account_users
from .models import Customer, Address, PasswordResetCode, ContactMessage  
from django.utils import timezone


class AddressSerializer(serializers.ModelSerializer):
    class Meta:
        model = Address
        fields = ['id', 'address_type', 'street_address', 'apartment', 
                  'county', 'subcounty', 'ward', 'city', 'state', 
                  'postal_code', 'country', 'is_default', 'created_at']
        read_only_fields = ['id', 'created_at']
    
    def validate(self, attrs):
        # Ensure country is Kenya for this system (partial updates may omit it)
        if 'country' in attrs and attrs['country'].strip().lower() != 'kenya':
            raise serializers.ValidationError({
                'country': 'This system only supports Kenyan addresses'
            })
        # County drives shipping-branch matching, so it is required when creating an address
        if self.instance is None and not attrs.get('county', '').strip():
            raise serializers.ValidationError({'county': 'County is required'})
        return attrs


class CustomerSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source='user.email', read_only=True)
    first_name = serializers.CharField(source='user.first_name', read_only=True)
    last_name = serializers.CharField(source='user.last_name', read_only=True)
    username = serializers.CharField(source='user.username', read_only=True)
    is_staff = serializers.BooleanField(source='user.is_staff', read_only=True)
    addresses = AddressSerializer(many=True, read_only=True)
    
    class Meta:
        model = Customer
        fields = ['id', 'username', 'email', 'first_name', 'last_name', 'is_staff',
                  'phone', 'date_of_birth', 'profile_image', 'loyalty_points', 
                  'addresses', 'created_at', 'updated_at']
        read_only_fields = ['id', 'loyalty_points', 'created_at', 'updated_at']


class UserRegistrationSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True, validators=[validate_password])
    password2 = serializers.CharField(write_only=True, required=True)
    phone = serializers.CharField(required=False, allow_blank=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    
    class Meta:
        model = User
        fields = ['username', 'email', 'password', 'password2', 
                  'first_name', 'last_name', 'phone', 'date_of_birth']
        extra_kwargs = {
            'first_name': {'required': True},
            'last_name': {'required': True},
            'email': {'required': True}
        }

    def validate(self, attrs):
        if attrs['password'] != attrs['password2']:
            raise serializers.ValidationError({"password": "Password fields didn't match."})
        
        if account_users(attrs['email']).exists():
            raise serializers.ValidationError({"email": "Email already exists."})
        
        return attrs

    def create(self, validated_data):
        validated_data.pop('password2')
        phone = validated_data.pop('phone', '')
        date_of_birth = validated_data.pop('date_of_birth', None)
        
        user = User.objects.create_user(
            username=validated_data['username'],
            email=validated_data['email'],
            first_name=validated_data['first_name'],
            last_name=validated_data['last_name'],
            password=validated_data['password']
        )
        
        # Update customer profile created by signal
        customer = user.customer
        customer.phone = phone
        customer.date_of_birth = date_of_birth
        customer.save()
        
        return user


class UserUpdateSerializer(serializers.ModelSerializer):
    phone = serializers.CharField(source='customer.phone', required=False)
    date_of_birth = serializers.DateField(source='customer.date_of_birth', required=False, allow_null=True)
    profile_image = serializers.ImageField(source='customer.profile_image', required=False, allow_null=True)
    
    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'email', 'phone', 'date_of_birth', 'profile_image']

    def update(self, instance, validated_data):
        customer_data = validated_data.pop('customer', {})
        
        # Update User fields
        instance.first_name = validated_data.get('first_name', instance.first_name)
        instance.last_name = validated_data.get('last_name', instance.last_name)
        instance.email = validated_data.get('email', instance.email)
        instance.save()
        
        # Update Customer fields
        customer = instance.customer
        customer.phone = customer_data.get('phone', customer.phone)
        customer.date_of_birth = customer_data.get('date_of_birth', customer.date_of_birth)
        
        if 'profile_image' in customer_data:
            customer.profile_image = customer_data['profile_image']
        
        customer.save()
        
        return instance


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(required=True, write_only=True)
    new_password = serializers.CharField(required=True, write_only=True, validators=[validate_password])
    new_password2 = serializers.CharField(required=True, write_only=True)

    def validate(self, attrs):
        if attrs['new_password'] != attrs['new_password2']:
            raise serializers.ValidationError({"new_password": "Password fields didn't match."})
        return attrs

    def validate_old_password(self, value):
        user = self.context['request'].user
        if not user.check_password(value):
            raise serializers.ValidationError("Old password is incorrect.")
        return value

    def save(self, **kwargs):
        user = self.context['request'].user
        user.set_password(self.validated_data['new_password'])
        user.save()
        return user

class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField(required=True)
    
    def validate(self, attrs):
        email = attrs.get('email')
        user = account_users(email).first()
        if user is None:
            # Don't reveal if user exists for security
            raise serializers.ValidationError({
                "email": "If an account exists with this email, a reset code will be sent."
            })
        
        # Check if user is active
        if not user.is_active:
            raise serializers.ValidationError({
                "email": "This account is inactive."
            })
        
        attrs['user'] = user
        return attrs


class PasswordResetCodeVerifySerializer(serializers.Serializer):
    code = serializers.CharField(required=True, max_length=6)
    uid = serializers.CharField(required=True)
    token = serializers.CharField(required=True)
    
    def validate(self, attrs):
        code = attrs.get('code')
        uid = attrs.get('uid')
        token = attrs.get('token')
        
        try:
            user = User.objects.get(pk=uid)
        except (User.DoesNotExist, ValueError):
            raise serializers.ValidationError({
                "code": "Invalid reset request."
            })
        
        # Validate token
        from .utils import account_activation_token
        if not account_activation_token.check_token(user, token):
            raise serializers.ValidationError({
                "code": "Invalid or expired reset link."
            })
        
        # Check if code is valid
        try:
            reset_code = PasswordResetCode.objects.get(
                user=user,
                code=code,
                is_used=False,
                expires_at__gt=timezone.now()
            )
        except PasswordResetCode.DoesNotExist:
            raise serializers.ValidationError({
                "code": "Invalid or expired reset code."
            })
        
        attrs['user'] = user
        attrs['reset_code'] = reset_code
        return attrs


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField(required=True)
    token = serializers.CharField(required=True)
    code = serializers.CharField(required=True, max_length=6)
    new_password = serializers.CharField(
        required=True, 
        write_only=True, 
        validators=[validate_password]
    )
    new_password2 = serializers.CharField(required=True, write_only=True)
    
    def validate(self, attrs):
        # Check passwords match
        if attrs['new_password'] != attrs['new_password2']:
            raise serializers.ValidationError({
                "new_password": "Password fields didn't match."
            })
        
        uid = attrs.get('uid')
        token = attrs.get('token')
        code = attrs.get('code')
        
        try:
            user = User.objects.get(pk=uid)
        except (User.DoesNotExist, ValueError):
            raise serializers.ValidationError({
                "new_password": "Invalid reset request."
            })
        
        # Validate token
        from .utils import account_activation_token
        if not account_activation_token.check_token(user, token):
            raise serializers.ValidationError({
                "new_password": "Invalid or expired reset link."
            })
        
        # Check if code is valid and unused
        try:
            reset_code = PasswordResetCode.objects.get(
                user=user,
                code=code,
                is_used=False,
                expires_at__gt=timezone.now()
            )
        except PasswordResetCode.DoesNotExist:
            raise serializers.ValidationError({
                "new_password": "Invalid or expired reset code."
            })
        
        attrs['user'] = user
        attrs['reset_code'] = reset_code
        return attrs

class ContactMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactMessage
        fields = ['id', 'name', 'email', 'message', 'created_at']
        read_only_fields = ['id', 'created_at']

    def validate_message(self, value):
        if len(value.strip()) < 10:
            raise serializers.ValidationError("Message must be at least 10 characters.")
        return value.strip()

    def validate_name(self, value):
        if len(value.strip()) < 2:
            raise serializers.ValidationError("Please enter your full name.")
        return value.strip()


class ContactMessageAdminSerializer(serializers.ModelSerializer):
    """Extended serializer for admin use — includes status and notes."""
    class Meta:
        model = ContactMessage
        fields = [
            'id', 'name', 'email', 'message',
            'status', 'admin_notes', 'ip_address',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'name', 'email', 'message', 'ip_address', 'created_at', 'updated_at']
