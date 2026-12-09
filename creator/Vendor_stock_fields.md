# Zoho Creator: Vendor_stock form fields

Fetched on 2026-12-06 using the Creator v2.1 Get Fields API for the
`Vendor_stock` form, with the default production environment. This is a
metadata snapshot, not an inventory of stock records.

All fields below were returned as non-mandatory. Stock Sync Key is unique;
all other fields were returned as non-unique.

| Display name | API link name | Field type | Metadata |
|---|---|---|---|
| Vendor ID | `Vendor_ID` | Single Line (1) | Max 255 characters |
| Vendor Name | `Vendor_Name` | Single Line (1) | Max 255 characters |
| Product Request ID | `Product_Request_ID` | Single Line (1) | Max 255 characters |
| Product Name | `Product_Name` | Single Line (1) | Max 255 characters |
| Description | `Description` | Multi Line (2) | Max 65,535 characters |
| Category | `Category` | Drop Down (12) | See options below |
| Material | `Material` | Single Line (1) | Max 255 characters |
| Colour | `Colour` | Single Line (1) | Max 255 characters |
| Size | `Size` | Single Line (1) | Max 255 characters |
| SKU | `SKU` | Single Line (1) | Max 255 characters |
| Cost Price | `Cost_Price` | Decimal (6) | Max 10 characters; 3 decimal places |
| Selling Price | `Selling_Price` | Decimal (6) | Max 10 characters; 3 decimal places |
| Stock Quantity | `Stock_Quantity` | Number (5) | Max 10 characters; 0 decimal places |
| Product Image | `Product_Image` | Unconfirmed (45) | API returned type 45; see note below |
| Stock Status | `Stock_Status` | Drop Down (12) | See options below |
| Website Product ID | `Website_Product_ID` | Single Line (1) | Max 255 characters |
| Stock Sync Key | `Stock_Sync_Key` | Single Line (1) | Max 255 characters; no duplicate values |

## Dropdown options

The API returned the same string for each option's key and value.

### Category (`Category`)

- `clothing`
- `accessories`
- `saree`

### Stock Status (`Stock_Status`)

- `Active`
- `Inactive`

## Integration notes

- Creator returned type `45` for Product Image. Its published type table does
  not identify `45`. A test confirmed that the field accepts image uploads
  and returns a list of images in the report API.
- Each approved variant uses a stable request-ID and variant-index sync key.
  SKU is optional and is not used for deduplication.
- Each record is created once and gets one variant photo. Retries reuse an
  existing record and photo rather than replacing stock values.
- Approval queues transfer to Creator; it does not publish on the website.

Source: [Zoho Creator Get Fields API v2.1](https://www.zoho.com/creator/help/api/v2.1/get-fields.html).
