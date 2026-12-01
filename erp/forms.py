from decimal import Decimal
from datetime import timedelta
import re

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.forms import BaseFormSet, BaseInlineFormSet, formset_factory, inlineformset_factory
from django.utils import timezone
from django.db.models.functions import Lower, Trim
from .quick_orders import parse_quick_order_lines, resolve_order_product
from .models import CompanyProfile, Customer, DailyActivity, Factory, GoldLedgerEntry, GoldPrice, Material, OpenMarketChannelOption, OpenMarketChannelSetting, OpenMarketProduct, Order, Product, ProductAlias, ProductColor, PurchaseBatch, PurchaseEntry, PurchaseSupplier, ReceivableAccount, SaleItem, SaleTransaction
from .marketplace_options import normalize_option_blueprint
from .marketplace_rules import naver_option_price_error


class OpenMarketProductForm(forms.ModelForm):
    class Meta:
        model = OpenMarketProduct
        fields = ("name", "brand", "model_name", "manufacturer", "origin_country", "category",
                  "default_weight", "pricing_material", "silver_price_per_gram", "base_labor_cost", "target_margin_rate", "naver_fee_rate",
                  "coupang_fee_rate", "description", "detail_page_html", "active")
        widgets = {"description": forms.Textarea(attrs={"rows": 3}),
                   "detail_page_html": forms.Textarea(attrs={"rows": 5})}


class OpenMarketProductNameForm(forms.ModelForm):
    class Meta:
        model = OpenMarketProduct
        fields = ("name",)
        widgets = {"name": forms.TextInput(attrs={
            "autofocus": True,
            "placeholder": "예: 데일리 골드 목걸이",
        })}


class OpenMarketWorkspaceForm(forms.ModelForm):
    target_channels = forms.MultipleChoiceField(
        label="등록 대상 채널", choices=OpenMarketChannelSetting.CHANNEL_CHOICES,
        widget=forms.CheckboxSelectMultiple, required=False,
    )

    class Meta:
        model = OpenMarketProduct
        fields = ("name", "brand", "category", "model_name", "manufacturer", "origin_country",
                  "default_weight", "pricing_material", "silver_price_per_gram", "base_labor_cost", "target_margin_rate", "naver_fee_rate",
                  "coupang_fee_rate", "description", "detail_page_html", "image", "target_channels",
                  "workspace_status", "ai_instruction", "image_instruction", "memo",
                  "option_blueprint", "option_default_stock")
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "고객에게 보여줄 핵심 설명"}),
            "detail_page_html": forms.Textarea(attrs={"rows": 5, "placeholder": "상세페이지 본문 또는 HTML"}),
            "ai_instruction": forms.Textarea(attrs={"rows": 3, "placeholder": "예: 30대 여성, 선물용, 고급스럽고 간결한 문체"}),
            "image_instruction": forms.Textarea(attrs={"rows": 3, "placeholder": "예: 흰 배경, 제품 중앙 정렬, 금색은 자연스럽게"}),
            "memo": forms.Textarea(attrs={"rows": 2}),
            "image": forms.ClearableFileInput(attrs={"accept": ".jpg,.jpeg,.png,.webp,.gif"}),
            "option_blueprint": forms.HiddenInput(attrs={"data-option-blueprint": ""}),
            "option_default_stock": forms.NumberInput(attrs={"min": "0", "step": "1"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["option_default_stock"].required = False

    def clean_target_channels(self):
        return list(self.cleaned_data.get("target_channels") or [])

    def clean_option_blueprint(self):
        if self.is_bound and "option_blueprint" not in self.data:
            return self.instance.option_blueprint or {}
        try:
            return normalize_option_blueprint(self.cleaned_data.get("option_blueprint"))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def clean_option_default_stock(self):
        value = self.cleaned_data.get("option_default_stock")
        return value if value is not None else (self.instance.option_default_stock or 999)


class OpenMarketChannelSettingForm(forms.ModelForm):
    NOTICE_REFERENCE_CHOICES = (
        ("0", "네이버 기본 안내문 사용"),
        ("1", "상품 상세설명 참조"),
    )
    notice_return_cost_reason = forms.ChoiceField(label="제품 하자·오배송 반품 안내", choices=NOTICE_REFERENCE_CHOICES, required=False)
    notice_no_refund_reason = forms.ChoiceField(label="단순변심 청약철회 제한 안내", choices=NOTICE_REFERENCE_CHOICES, required=False)
    notice_quality_assurance_standard = forms.ChoiceField(label="교환·반품·품질보증 기준", choices=NOTICE_REFERENCE_CHOICES, required=False)
    notice_compensation_procedure = forms.ChoiceField(label="환불·지연배상 절차", choices=NOTICE_REFERENCE_CHOICES, required=False)
    notice_trouble_shooting_contents = forms.ChoiceField(label="소비자 분쟁 처리 기준", choices=NOTICE_REFERENCE_CHOICES, required=False)
    notice_material = forms.CharField(label="소재", max_length=200, required=False)
    notice_purity = forms.CharField(label="순도", max_length=200, required=False)
    notice_band_material = forms.CharField(label="밴드 재질", max_length=200, required=False, help_text="시계 상품에만 입력합니다.")
    notice_weight = forms.CharField(label="중량", max_length=200, required=False)
    notice_manufacturer = forms.CharField(label="제조자(사)", max_length=200, required=False)
    notice_producer = forms.CharField(label="제조국", max_length=200, required=False, help_text="원산지와 가공지가 다를 때 입력합니다.")
    notice_size = forms.CharField(label="치수", max_length=200, required=False)
    notice_caution = forms.CharField(label="착용 시 주의사항", max_length=1500, required=False, widget=forms.Textarea(attrs={"rows": 2}))
    notice_specification = forms.CharField(label="주요 사양", max_length=1500, required=False, widget=forms.Textarea(attrs={"rows": 2}))
    notice_provide_warranty = forms.CharField(label="보증서 제공 여부", max_length=200, required=False)
    notice_warranty_policy = forms.CharField(label="품질 보증 기준", max_length=1500, required=False, widget=forms.Textarea(attrs={"rows": 2}))
    notice_after_service_director = forms.CharField(label="A/S 책임자와 전화번호", max_length=200, required=False)

    JEWELLERY_NOTICE_FIELDS = {
        "notice_return_cost_reason": "returnCostReason",
        "notice_no_refund_reason": "noRefundReason",
        "notice_quality_assurance_standard": "qualityAssuranceStandard",
        "notice_compensation_procedure": "compensationProcedure",
        "notice_trouble_shooting_contents": "troubleShootingContents",
        "notice_material": "material",
        "notice_purity": "purity",
        "notice_band_material": "bandMaterial",
        "notice_weight": "weight",
        "notice_manufacturer": "manufacturer",
        "notice_producer": "producer",
        "notice_size": "size",
        "notice_caution": "caution",
        "notice_specification": "specification",
        "notice_provide_warranty": "provideWarranty",
        "notice_warranty_policy": "warrantyPolicy",
        "notice_after_service_director": "afterServiceDirector",
    }
    JEWELLERY_NOTICE_DEFAULTS = {
        "notice_return_cost_reason": "1", "notice_no_refund_reason": "1",
        "notice_quality_assurance_standard": "1", "notice_compensation_procedure": "1",
        "notice_trouble_shooting_contents": "1", "notice_material": "상품상세 참조",
        "notice_purity": "상품상세 참조", "notice_weight": "상품상세 참조",
        "notice_manufacturer": "상품상세 참조", "notice_size": "상품상세 참조",
        "notice_caution": "상품상세 참조", "notice_specification": "상품상세 참조",
        "notice_provide_warranty": "상품상세 참조", "notice_warranty_policy": "상품상세 참조",
        "notice_after_service_director": "상품상세 참조",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "field"
        self.fields["category_code"].help_text = "위 카테고리 찾기에서 선택하면 자동으로 입력됩니다. 직접 수정은 예외적인 경우에만 사용하세요."
        self.fields["channel_product_name"].help_text = "비워 두면 공통 상품명을 사용합니다."
        self.fields["notice_data"].help_text = "카테고리에 맞는 상품정보고시 JSON입니다. 등록 전 직접 확인·수정하세요."
        self.fields["extra_attributes"].help_text = "배송지, 추가 속성 등 채널 API에 더 보낼 JSON입니다. 고급 설정입니다."
        notice_data = self.instance.notice_data if self.instance and isinstance(self.instance.notice_data, dict) else {}
        jewellery = notice_data.get("jewellery", {}) if isinstance(notice_data.get("jewellery"), dict) else {}
        for form_name, api_name in self.JEWELLERY_NOTICE_FIELDS.items():
            self.fields[form_name].initial = jewellery.get(
                api_name, self.JEWELLERY_NOTICE_DEFAULTS.get(form_name, "")
            )
        if self.instance and self.instance.channel == "coupang":
            for name in ("naver_origin_status", "naver_channel_display_status", "after_service_phone",
                         "after_service_guide", "origin_area_code", "origin_area_content", "minor_purchasable"):
                self.fields[name].disabled = True
                self.fields[name].required = False

    def clean(self):
        cleaned = super().clean()
        base_original = cleaned.get("option_base_original_price")
        base_sale = cleaned.get("option_base_sale_price")
        if (base_original is None) != (base_sale is None):
            missing_field = "option_base_original_price" if base_original is None else "option_base_sale_price"
            self.add_error(missing_field, "할인 전 가격과 실제 판매가를 함께 입력해 주세요.")
        elif base_original is not None and base_original < base_sale:
            self.add_error("option_base_original_price", "기준 할인 전 가격은 기준 실제 판매가보다 낮을 수 없습니다.")
        if not self.instance or self.instance.channel != "naver" or cleaned.get("notice_type") != "JEWELLERY":
            return cleaned
        raw_notice = cleaned.get("notice_data") if isinstance(cleaned.get("notice_data"), dict) else {}
        notice = dict(raw_notice)
        existing = notice.get("jewellery", {}) if isinstance(notice.get("jewellery"), dict) else {}
        jewellery = dict(existing)
        for form_name, api_name in self.JEWELLERY_NOTICE_FIELDS.items():
            value = cleaned.get(form_name) or self.JEWELLERY_NOTICE_DEFAULTS.get(form_name)
            if value not in (None, ""):
                jewellery[api_name] = value
            else:
                jewellery.pop(api_name, None)
        notice["productInfoProvidedNoticeType"] = "JEWELLERY"
        notice["jewellery"] = jewellery
        cleaned["notice_data"] = notice
        return cleaned

    class Meta:
        model = OpenMarketChannelSetting
        fields = ("category_code", "category_name", "channel_product_name",
                  "option_base_original_price", "option_base_sale_price",
                  "delivery_method", "delivery_company_code",
                  "outbound_location_code", "return_center_code", "delivery_fee_type", "delivery_fee",
                  "return_fee", "notice_type", "notice_data", "naver_origin_status",
                  "naver_channel_display_status", "after_service_phone", "after_service_guide",
                  "origin_area_code", "origin_area_content", "minor_purchasable", "extra_attributes")
        widgets = {"category_name": forms.HiddenInput(),
                   "option_base_original_price": forms.NumberInput(attrs={"min": "0", "step": "100"}),
                   "option_base_sale_price": forms.NumberInput(attrs={"min": "0", "step": "100"}),
                   "notice_data": forms.Textarea(attrs={"rows": 8, "spellcheck": "false"}),
                   "extra_attributes": forms.Textarea(attrs={"rows": 8, "spellcheck": "false"})}


class OpenMarketChannelOptionForm(forms.ModelForm):
    class Meta:
        model = OpenMarketChannelOption
        fields = ("internal_variant", "seller_sku", "option_name_1", "option_value_1",
                  "option_name_2", "option_value_2", "option_name_3", "option_value_3",
                  "original_price", "sale_price", "stock_quantity", "active", "sort_order",
                  "manual_override")
        widgets = {
            "original_price": forms.NumberInput(attrs={"min": "0", "step": "100"}),
            "sale_price": forms.NumberInput(attrs={"min": "0", "step": "100"}),
            "stock_quantity": forms.NumberInput(attrs={"min": "0", "step": "1"}),
            "sort_order": forms.NumberInput(attrs={"min": "0", "step": "1"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "field"
        self.fields["seller_sku"].required = False
        self.fields["seller_sku"].help_text = "비워 두면 ERP가 채널별 관리번호를 자동 생성합니다."
        self.fields["seller_sku"].widget.attrs["placeholder"] = "예: ORO-362-N-14K-Y"
        self.fields["option_name_1"].widget.attrs["placeholder"] = "예: 주얼리 사이즈"
        self.fields["option_value_1"].widget.attrs["placeholder"] = "예: 14K(45cm)"
        self.fields["option_name_2"].widget.attrs["placeholder"] = "예: 색상"
        self.fields["option_value_2"].widget.attrs["placeholder"] = "예: 옐로우골드"
        self.fields["option_name_3"].widget.attrs["placeholder"] = "예: 호수"
        self.fields["option_value_3"].widget.attrs["placeholder"] = "예: 12호"
        self.fields["original_price"].widget.attrs["placeholder"] = "할인 전"
        self.fields["sale_price"].widget.attrs["placeholder"] = "실제 판매가"
        if self.instance and self.instance.setting_id:
            self.fields["internal_variant"].queryset = self.instance.setting.product.variants.all()

    def clean(self):
        cleaned = super().clean()
        for number, label in ((2, "두 번째"), (3, "세 번째")):
            name = cleaned.get(f"option_name_{number}", "").strip()
            value = cleaned.get(f"option_value_{number}", "").strip()
            if bool(name) != bool(value):
                raise ValidationError(f"{label} 옵션은 옵션명과 옵션값을 함께 입력하세요.")
        original_price, sale_price = cleaned.get("original_price"), cleaned.get("sale_price")
        if original_price is not None and sale_price is not None and original_price < sale_price:
            self.add_error("original_price", "정상가는 판매가보다 낮을 수 없습니다.")
        return cleaned


class BaseOpenMarketChannelOptionFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        rows = [form.cleaned_data for form in self.forms
                if form.cleaned_data and not form.cleaned_data.get("DELETE")
                and form.cleaned_data.get("option_value_1")]
        active_rows = [row for row in rows if row.get("active")]
        if not active_rows:
            return
        group_1 = {row.get("option_name_1", "").strip() for row in active_rows}
        group_2 = {row.get("option_name_2", "").strip() for row in active_rows}
        group_3 = {row.get("option_name_3", "").strip() for row in active_rows}
        if len(group_1) > 1 or len(group_2) > 1 or len(group_3) > 1:
            raise ValidationError("한 마켓 내 모든 판매 옵션의 옵션명 1·2·3은 같아야 합니다.")
        combinations = [(row.get("option_value_1", "").strip(), row.get("option_value_2", "").strip(),
                         row.get("option_value_3", "").strip())
                        for row in active_rows]
        if len(combinations) != len(set(combinations)):
            raise ValidationError("같은 옵션값 조합을 중복해서 등록할 수 없습니다.")
        if self.instance.channel == "naver":
            discounts = {
                (row.get("original_price") if row.get("original_price") is not None else row["sale_price"])
                - row["sale_price"]
                for row in active_rows
            }
            if len(discounts) > 1:
                raise ValidationError(
                    "네이버는 한 상품에 즉시할인액 하나를 적용합니다. "
                    "모든 옵션의 '정상가 - 판매가' 금액을 같게 맞춰 주세요."
                )
            price_error = naver_option_price_error([
                row.get("original_price") if row.get("original_price") is not None else row.get("sale_price")
                for row in active_rows
            ])
            if price_error:
                raise ValidationError(price_error)


OpenMarketChannelOptionFormSet = inlineformset_factory(
    OpenMarketChannelSetting, OpenMarketChannelOption, form=OpenMarketChannelOptionForm,
    formset=BaseOpenMarketChannelOptionFormSet, extra=1, can_delete=True,
)


class StyledForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "field"


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def clean(self, data, initial=None):
        files = data if isinstance(data, (list, tuple)) else [data]
        return [super(MultipleFileField, self).clean(item, initial) for item in files if item]


class DailyActivityForm(StyledForm):
    status = forms.ChoiceField(label="처리 상태", choices=DailyActivity.STATUS_CHOICES, required=False, initial="planned")
    images = MultipleFileField(
        label="첨부 사진", required=False,
        widget=MultipleFileInput(attrs={"accept": ".jpg,.jpeg,.png,.webp,.gif"}),
        validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp", "gif"])],
    )

    class Meta:
        model = DailyActivity
        fields = ["activity_date", "status", "content", "result"]
        widgets = {
            "activity_date": forms.DateInput(attrs={"type": "date"}),
            "content": forms.Textarea(attrs={"rows": 2, "placeholder": "계획하거나 처리한 업무를 입력하세요."}),
            "result": forms.Textarea(attrs={"rows": 2, "placeholder": "처리 결과 (선택)"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["activity_date"].initial = timezone.localdate()

    def clean_status(self):
        return self.cleaned_data.get("status") or "done"


class DailyActivityPlanForm(DailyActivityForm):
    """A plan is saved before any processing result is recorded."""
    class Meta(DailyActivityForm.Meta):
        fields = ["activity_date", "content"]
        labels = {"content": "계획 내용"}
        widgets = {
            "activity_date": forms.DateInput(attrs={"type": "date"}),
            "content": forms.Textarea(attrs={"rows": 3, "placeholder": "이 날짜에 할 업무를 입력하세요."}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("status", None)

    def save(self, commit=True):
        activity = super().save(commit=False)
        activity.status = "planned"
        activity.result = ""
        activity.completed_at = None
        if commit:
            activity.save()
        return activity


class FactoryForm(StyledForm):
    class Meta:
        model = Factory
        fields = ["name", "contact", "phone", "memo"]


class GoldPriceForm(StyledForm):
    class Meta:
        model = GoldPrice
        fields = ["market_type", "price_date", "source_price_per_gram", "source_price_per_don", "application_rate", "source_name", "source_url", "is_confirmed", "memo"]
        widgets = {"price_date": forms.DateInput(attrs={"type": "date"})}


class GoldLedgerEntryForm(StyledForm):
    class Meta:
        model = GoldLedgerEntry
        fields = ["entry_date", "entry_type", "destination_type", "purchase_supplier", "material", "actual_weight", "reference_no", "memo", "image"]
        widgets = {"entry_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["entry_date"].initial = timezone.localdate()
        self.fields["entry_type"].choices = [("issue", "금 불출"), ("adjustment", "재고 조정")]
        self.fields["purchase_supplier"].queryset = PurchaseSupplier.objects.filter(active=True)
        self.fields["purchase_supplier"].required = False
        self.fields["material"].queryset = Material.objects.filter(active=True)
        self.fields["material"].required = False
        self.fields["actual_weight"].required = False
        if not self.is_bound:
            material_24k = self.fields["material"].queryset.filter(name__iexact="24K").first()
            if material_24k:
                self.fields["material"].initial = material_24k.pk

    def clean(self):
        cleaned = super().clean()
        entry_type = cleaned.get("entry_type")
        if entry_type == "issue" and cleaned.get("destination_type") == "purchase_supplier" and not cleaned.get("purchase_supplier"):
            self.add_error("purchase_supplier", "금이 전달될 매입처를 선택하세요.")
        if not cleaned.get("material"):
            self.add_error("material", "재질을 선택하세요.")
        if cleaned.get("actual_weight") is None:
            self.add_error("actual_weight", "중량을 입력하세요.")
        return cleaned


class PurchaseSupplierForm(StyledForm):
    class Meta:
        model = PurchaseSupplier
        fields = ["name", "contact", "phone", "default_loss_rate", "memo"]
        widgets = {"default_loss_rate": forms.NumberInput(attrs={"min": "0", "step": "0.01", "placeholder": "매입처 기본 해리율"})}


class PurchaseEntryForm(StyledForm):
    class Meta:
        model = PurchaseEntry
        fields = ["purchase_date", "supplier", "material", "actual_weight", "loss_rate", "purchase_amount", "reference_no", "memo", "image"]
        widgets = {"purchase_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["purchase_date"].initial = timezone.localdate()
        self.fields["supplier"].queryset = PurchaseSupplier.objects.filter(active=True)
        self.fields["material"].queryset = Material.objects.filter(active=True)
        self.fields["loss_rate"].required = False

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("loss_rate") is None:
            supplier, material = cleaned.get("supplier"), cleaned.get("material")
            cleaned["loss_rate"] = supplier.default_loss_rate if supplier and supplier.default_loss_rate is not None else material.default_loss_rate if material else Decimal("0")
        return cleaned


class PurchaseHeaderForm(forms.Form):
    purchase_date = forms.DateField(label="매입일", widget=forms.DateInput(attrs={"type": "date", "class": "field"}))
    supplier = forms.ModelChoiceField(label="매입처", queryset=PurchaseSupplier.objects.none(), widget=forms.Select(attrs={"class": "field"}))
    reference_no = forms.CharField(label="매입번호", max_length=30, required=False, widget=forms.TextInput(attrs={"class": "field", "placeholder": "비우면 자동 발급"}))
    image = forms.FileField(label="전표", required=False, validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp", "gif", "pdf"])], widget=forms.ClearableFileInput(attrs={"class": "field", "accept": ".jpg,.jpeg,.png,.webp,.gif,.pdf"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = PurchaseSupplier.objects.filter(active=True)
        if not self.is_bound:
            self.fields["purchase_date"].initial = timezone.localdate()

    def clean_reference_no(self):
        value = self.cleaned_data.get("reference_no", "").strip()
        if value and PurchaseBatch.objects.filter(reference_no=value).exists():
            raise ValidationError("이미 사용 중인 매입번호입니다.")
        return value


class PurchaseLineForm(StyledForm):
    class Meta:
        model = PurchaseEntry
        fields = ["item_name", "material", "actual_weight", "loss_rate", "purchase_amount", "memo"]
        widgets = {
            "actual_weight": forms.NumberInput(attrs={"min": "0", "step": "0.001"}),
            "loss_rate": forms.NumberInput(attrs={"min": "0", "step": "0.01"}),
            "purchase_amount": forms.NumberInput(attrs={"min": "0", "step": "1"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item_name"].required = False
        self.fields["material"].queryset = Material.objects.filter(active=True)
        self.fields["material"].required = False
        self.fields["actual_weight"].required = False
        self.fields["loss_rate"].required = False
        self.fields["purchase_amount"].required = False


class BasePurchaseLineFormSet(BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        active = []
        for form in self.forms:
            data = form.cleaned_data
            if data.get("DELETE"):
                continue
            if data.get("item_name") or data.get("material") or data.get("actual_weight"):
                active.append(form)
                if not data.get("item_name"):
                    form.add_error("item_name", "매입 품목명을 입력하세요.")
                if not data.get("material"):
                    form.add_error("material", "재질을 선택하세요.")
                if not data.get("actual_weight") or data["actual_weight"] <= 0:
                    form.add_error("actual_weight", "0보다 큰 중량을 입력하세요.")
        if not active:
            raise ValidationError("아무것도 입력되지 않았습니다.")


PurchaseLineFormSet = formset_factory(PurchaseLineForm, formset=BasePurchaseLineFormSet, extra=5, can_delete=True)


class CustomerForm(StyledForm):
    receivable_account_names = forms.CharField(
        label="미수 계정", required=False,
        help_text="쉼표로 구분하세요. 예: 코코 미수, 로프 미수",
        widget=forms.TextInput(attrs={"placeholder": "코코 미수, 로프 미수"}),
    )

    class Meta:
        model = Customer
        fields = ["name", "customer_type", "settlement_type", "contact", "phone", "default_loss_rate", "supplier_name_override", "receivable_accounts_enabled", "memo"]
        widgets = {
            "default_loss_rate": forms.NumberInput(attrs={"min": "0", "step": "0.01", "placeholder": "미설정 시 재질 기본값 적용"}),
            "supplier_name_override": forms.TextInput(attrs={"placeholder": "비워두면 기초관리의 기본 공급자명 사용"}),
        }

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        duplicate = Customer.objects.annotate(
            normalized_name=Lower(Trim("name")),
        ).filter(normalized_name=name.lower())
        if self.instance.pk:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if duplicate.exists():
            raise ValidationError("이미 등록된 거래처명입니다.")
        return name

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["receivable_account_names"].initial = ", ".join(
                self.instance.receivable_accounts.filter(active=True).values_list("name", flat=True)
            )

    def clean_receivable_account_names(self):
        names = [value.strip() for value in self.cleaned_data.get("receivable_account_names", "").split(",") if value.strip()]
        if len(names) != len({value.casefold() for value in names}):
            raise ValidationError("미수 계정명을 중복해서 입력할 수 없습니다.")
        return names

    def save(self, commit=True):
        customer = super().save(commit=commit)
        if commit:
            names = self.cleaned_data.get("receivable_account_names", [])
            existing = {account.name.casefold(): account for account in customer.receivable_accounts.all()}
            keep_ids = []
            for name in names:
                account = existing.get(name.casefold())
                if account:
                    account.name, account.active = name, True
                    account.save(update_fields=["name", "active"])
                else:
                    account = ReceivableAccount.objects.create(customer=customer, name=name)
                keep_ids.append(account.pk)
            customer.receivable_accounts.exclude(pk__in=keep_ids).update(active=False)
        return customer


class ProductForm(StyledForm):
    class Meta:
        model = Product
        fields = [
            "name", "code", "image", "unit_price", "production_source", "sales_unit",
            "weight_required", "purchase_supplier",
            "default_purchase_loss_rate", "default_purchase_labor", "stock_quantity", "active",
        ]


class MaterialForm(StyledForm):
    class Meta:
        model = Material
        fields = ["name", "purity_rate", "default_loss_rate", "apply_loss_rate", "active"]


class ProductColorForm(StyledForm):
    class Meta:
        model = ProductColor
        fields = ["code", "name", "active"]


class CompanyProfileForm(StyledForm):
    weight_decimal_places = forms.TypedChoiceField(
        label="중량 표시 소수점",
        choices=CompanyProfile.WEIGHT_DECIMAL_CHOICES,
        coerce=int,
        required=False,
        help_text="다음 자리에서 반올림하며 최대 3자리까지 설정할 수 있습니다.",
    )

    class Meta:
        model = CompanyProfile
        fields = ["supplier_name", "supplier_phone", "weight_decimal_places"]

    def clean_weight_decimal_places(self):
        value = self.cleaned_data.get("weight_decimal_places")
        return value if value is not None else (self.instance.weight_decimal_places or 2)


class OrderForm(StyledForm):
    class Meta:
        model = Order
        fields = [
            "source_type", "ordered_at", "due_date", "customer", "model_number",
            "raw_order_text", "order_image", "material", "color", "delivery_type",
            "length_spec", "option_detail", "quantity", "status", "memo",
        ]
        widgets = {
            "ordered_at": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "model_number": forms.TextInput(attrs={"autocomplete": "off", "list": "model-suggestions", "placeholder": "사진주문·단일주문 모델번호"}),
            "raw_order_text": forms.Textarea(attrs={"rows": 4, "placeholder": "한 줄에 제품 하나씩 입력\n14kp 1.3mm로프 5M\n18kp 1.3mm로프 5M"}),
            "length_spec": forms.TextInput(attrs={"placeholder": "예: 42cm 또는 1M/2M"}),
            "option_detail": forms.TextInput(attrs={"placeholder": "예: 붕어장식, 연장고리 없음"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.fields["ordered_at"].initial = timezone.localdate()
            self.fields["due_date"].initial = timezone.localdate() + timedelta(days=7)
        self.fields["customer"].queryset = Customer.objects.filter(customer_type="sales")
        self.fields["material"].queryset = Material.objects.filter(active=True)
        self.fields["quantity"].label = "수량(완제품) / 길이M(반제품)"
        for name in ("customer", "model_number", "ordered_at"):
            self.fields[name].required = True
        self.fields["model_number"].required = False

    def clean(self):
        cleaned = super().clean()
        customer = cleaned.get("customer")
        quantity = cleaned.get("quantity")
        ordered_at = cleaned.get("ordered_at")
        if ordered_at and not cleaned.get("due_date"):
            cleaned["due_date"] = ordered_at + timedelta(days=7)
        model_number = (cleaned.get("model_number") or "").strip()
        product = resolve_order_product(model_number)
        if product:
            cleaned["product"] = product
        else:
            cleaned["product"] = None
        raw = cleaned.get("raw_order_text") or ""
        source_type = cleaned.get("source_type")
        if source_type == "quick" and raw.strip():
            parsed_lines, invalid_lines = parse_quick_order_lines(raw, quantity or 1)
            if invalid_lines:
                self.add_error("raw_order_text", f"해석할 수 없는 주문이 있습니다: {', '.join(map(str, invalid_lines))}번째 줄")
            cleaned["parsed_lines"] = parsed_lines
        else:
            cleaned["parsed_lines"] = []
        if not model_number and not cleaned["parsed_lines"]:
            self.add_error("model_number", "모델번호를 입력하거나 빠른 주문 원문을 입력하세요.")
        if not cleaned.get("material"):
            material_match = re.search(r"(?i)(14\s*k|18\s*k|24\s*k|925\s*silver)", raw)
            if material_match:
                material_name = re.sub(r"\s+", "", material_match.group(1)).upper()
                if material_name == "925SILVER":
                    material_name = "925 Silver"
                cleaned["material"] = Material.objects.filter(name__iexact=material_name, active=True).first()
        if not cleaned.get("length_spec"):
            length_match = re.search(r"(?i)\b\d+(?:\.\d+)?\s*(?:cm|m)(?:\s*/\s*\d+(?:\.\d+)?\s*m)?\b", raw)
            if length_match:
                cleaned["length_spec"] = length_match.group(0).replace(" ", "")
        if not cleaned.get("color"):
            color_match = re.search(r"(?i)(?:^|\s)(P|G|W|핑크|옐로우|화이트)(?:\s|$)", raw)
            if color_match:
                cleaned["color"] = {"P": "핑크", "G": "옐로우", "W": "화이트"}.get(color_match.group(1).upper(), color_match.group(1))
        if customer and customer.customer_type != "sales":
            self.add_error("customer", "판매처만 선택할 수 있습니다.")
        if quantity is not None and quantity <= 0:
            self.add_error("quantity", "주문량은 0보다 커야 합니다.")
        if cleaned.get("delivery_type") == "finished" and quantity is not None and quantity != quantity.to_integral_value():
            self.add_error("quantity", "완제품 수량은 정수로 입력하세요.")
        if cleaned.get("delivery_type") == "semi" and cleaned.get("length_spec"):
            meter_match = re.fullmatch(r"(?i)\s*(\d+(?:\.\d+)?)\s*m\s*", cleaned["length_spec"])
            if meter_match:
                cleaned["quantity"] = Decimal(meter_match.group(1))
        return cleaned

    def save(self, commit=True):
        order = super().save(commit=False)
        order.product = self.cleaned_data.get("product")
        if order.product:
            order.weight = order.product.default_weight or 0
            order.unit_price = order.product.unit_price
        else:
            order.weight = 0
            order.unit_price = 0
        if commit:
            order.save()
        return order


class SaleHeaderForm(forms.Form):
    customer = forms.ModelChoiceField(label="거래처", queryset=Customer.objects.none())
    receivable_account = forms.ModelChoiceField(label="미수 계정", queryset=ReceivableAccount.objects.none(), required=False)
    ordered_at = forms.DateField(label="거래일", widget=forms.DateInput(attrs={"type": "date"}), initial=timezone.localdate)
    status = forms.ChoiceField(label="상태", choices=SaleTransaction.STATUS_CHOICES, initial="new", widget=forms.HiddenInput())
    memo = forms.CharField(label="거래 비고", required=False, widget=forms.TextInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = Customer.objects.filter(customer_type="sales")
        self.fields["receivable_account"].queryset = ReceivableAccount.objects.filter(
            active=True, customer__receivable_accounts_enabled=True,
        ).select_related("customer")
        for field in self.fields.values():
            field.widget.attrs["class"] = "field"

    def clean(self):
        cleaned = super().clean()
        customer = cleaned.get("customer")
        account = cleaned.get("receivable_account")
        if not customer:
            return cleaned
        enabled_accounts = customer.receivable_accounts.filter(active=True)
        if customer.receivable_accounts_enabled and enabled_accounts.exists() and not account:
            self.add_error("receivable_account", "미수 계정을 선택하세요.")
        elif account and (not customer.receivable_accounts_enabled or account.customer_id != customer.pk or not account.active):
            self.add_error("receivable_account", "선택한 거래처에서 사용 중인 미수 계정만 선택할 수 있습니다.")
        return cleaned


class MoneyDecimalField(forms.DecimalField):
    def to_python(self, value):
        if isinstance(value, str):
            value = value.replace(",", "").replace("₩", "").strip()
        return super().to_python(value)


class SaleLineForm(forms.Form):
    item_id = forms.IntegerField(required=False, widget=forms.HiddenInput())
    entry_type = forms.ChoiceField(
        label="구분",
        choices=(("sale", "판매"), ("return", "반품"), ("payment", "결제")),
        initial="sale",
    )
    model_number = forms.CharField(label="모델번호", max_length=40, required=False, widget=forms.TextInput(attrs={"autocomplete": "off"}))
    material = forms.ModelChoiceField(label="재질", queryset=Material.objects.none(), required=False)
    color = forms.ModelChoiceField(label="색상", queryset=ProductColor.objects.none(), required=False)
    weight = forms.DecimalField(label="총중량(g)", max_digits=10, decimal_places=3, required=False)
    settlement_weight = forms.DecimalField(label="정산중량(g)", max_digits=10, decimal_places=3, required=False)
    loss_rate = forms.DecimalField(label="해리율(%)", max_digits=6, decimal_places=2, required=False)
    quantity = forms.DecimalField(
        label="수량", max_digits=12, decimal_places=2, min_value=Decimal("0.01"),
        required=False, initial=1, widget=forms.NumberInput(attrs={"step": "any", "inputmode": "decimal"}),
    )
    unit_price = MoneyDecimalField(label="공임", max_digits=12, decimal_places=0, required=False, initial=0, widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}))
    memo = forms.CharField(label="비고", max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].queryset = Material.objects.filter(active=True)
        self.fields["color"].queryset = ProductColor.objects.filter(active=True)
        for field in self.fields.values():
            field.widget.attrs["class"] = "field"

    def clean(self):
        cleaned = super().clean()
        model_number = (cleaned.get("model_number") or "").strip()
        entry_type = cleaned.get("entry_type") or "sale"
        # loss_rate, quantity and zero labor can be filled automatically in otherwise blank rows.
        # They must not turn an unused extra row into a required transaction line.
        meaningful_fields = ("model_number", "material", "color", "weight", "settlement_weight", "memo")
        entered = entry_type == "payment" or any(
            str(self.data.get(self.add_prefix(field), "")).strip() for field in meaningful_fields
        )
        raw_price = str(self.data.get(self.add_prefix("unit_price"), "")).replace(",", "").replace("₩", "").strip()
        entered = entered or raw_price not in ("", "0")
        cleaned["_entered"] = entered
        if entry_type == "payment":
            cleaned["model_number"] = "결제"
            model_number = "결제"
            cleaned["catalog_product"] = None
            cleaned["material"] = Material.objects.filter(name__iexact="24K", active=True).first()
            cleaned["color"] = None
            cleaned["loss_rate"] = Decimal("0")
            cleaned["quantity"] = 1
            if cleaned["material"] is None:
                self.add_error("material", "기초관리에서 활성 상태의 24K 재질을 등록하세요.")
        if not model_number:
            if entered:
                self.add_error("model_number", "입력한 행의 모델번호를 입력하세요.")
            return cleaned
        product = None if entry_type == "payment" else Product.objects.filter(code__iexact=model_number, active=True).first()
        if product is None and entry_type != "payment":
            alias = ProductAlias.objects.select_related("product").filter(alias__iexact=model_number, product__active=True).first()
            product = alias.product if alias else None
        cleaned["catalog_product"] = product
        if product:
            cleaned["unit_price"] = cleaned.get("unit_price") or product.unit_price
        weight_required = not product or product.weight_required
        if cleaned.get("material") and cleaned["material"].name.lower() == "925 silver" and not product:
            weight_required = False
        required_fields = [("material", "재질을 선택하세요."), ("unit_price", "단가를 입력하세요."), ("quantity", "수량을 입력하세요.")]
        if weight_required:
            required_fields.append(("weight", "중량을 입력하세요."))
        elif cleaned.get("weight") is None:
            cleaned["weight"] = Decimal("0")
        for field, message in required_fields:
            if cleaned.get(field) is None:
                self.add_error(field, message)
        if entry_type != "payment":
            for field, message in (
                ("weight", "판매·반품 중량은 음수로 입력할 수 없습니다."),
                ("settlement_weight", "판매·반품 정산중량은 음수로 입력할 수 없습니다."),
                ("unit_price", "판매·반품 공임은 음수로 입력할 수 없습니다."),
            ):
                if cleaned.get(field) is not None and cleaned[field] < 0:
                    self.add_error(field, message)
        return cleaned


class BaseSaleLineFormSet(BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        entered_lines = [
            form for form in self.forms
            if not form.cleaned_data.get("DELETE") and form.cleaned_data.get("_entered")
        ]
        if not entered_lines:
            raise ValidationError("아무것도 입력되지 않았습니다. 주문 등록 실패")


SaleLineFormSet = formset_factory(
    SaleLineForm, formset=BaseSaleLineFormSet,
    extra=5, min_num=0, validate_min=False, can_delete=True,
)
