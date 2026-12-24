-- Sample rows for the pc_insurance subset (see 01_schema.sql for the source
-- fixture note). Volumes are deliberately small: discovery reads structure,
-- not content.

INSERT INTO "Policy" ("Policy_Identifier", "Effective_Date", "Expiration_Date", "Policy_Number", "Status_Code", "Geographic_Location_Identifier") VALUES
    (1, '2026-01-01 00:00:00', '2026-12-31 00:00:00', 'POL-2026-0001', 'ACTIVE', 100),
    (2, '2026-02-01 00:00:00', '2027-01-31 00:00:00', 'POL-2026-0002', 'ACTIVE', 100),
    (3, '2026-03-01 00:00:00', '2027-02-28 00:00:00', 'POL-2026-0003', 'LAPSED', 200);

INSERT INTO "Claim" ("Claim_Identifier", "Catastrophe_Identifier", "Claim_Description", "Claims_Made_Date", "Company_Claim_Number", "Company_Subclaim_Number", "Insurable_Object_Identifier", "Occurrence_Identifier", "Entry_Into_Claims_Made_Program_Date", "Claim_Open_Date", "Claim_Close_Date", "Claim_Reopen_Date", "Claim_Status_Code", "Claim_Reported_Date") VALUES
    (1, NULL, 'Water damage to insured warehouse', '2026-04-02 09:15:00', 'CLM-0001', 'CLM-0001-S1', NULL, NULL, NULL, '2026-04-02 10:00:00', '2026-05-11 17:30:00', NULL, 'CLOSED', '2026-04-02 11:05:00'),
    (2, NULL, 'Hail impact on fleet vehicles', '2026-06-17 14:40:00', 'CLM-0002', NULL, NULL, NULL, NULL, '2026-06-17 15:20:00', NULL, NULL, 'OPEN', '2026-06-17 16:00:00'),
    (3, NULL, 'Fire damage to stored inventory', '2026-09-30 08:05:00', 'CLM-0003', 'CLM-0003-S1', NULL, NULL, NULL, '2026-09-30 09:00:00', '2026-10-25 18:00:00', '2026-11-04 09:30:00', 'REOPENED', '2026-09-30 09:45:00');

INSERT INTO "Claim_Amount" ("Claim_Amount_Identifier", "Claim_Identifier", "Claim_Offer_Identifier", "Amount_Type_Code", "Event_Date", "Claim_Amount", "Insurance_Type_Code") VALUES
    (101, 1, NULL, 'INCURRED', '2026-05-11 17:30:00', 18250.00, 'PROPERTY'),
    (102, 2, NULL, 'ESTIMATED', '2026-06-20 12:00:00', 7430.50, 'AUTO'),
    (103, 3, NULL, 'INCURRED', '2026-10-25 18:00:00', 53120.75, 'PROPERTY');

INSERT INTO "Policy_Amount" ("Policy_Amount_Identifier", "Geographic_Location_Identifier", "Policy_Identifier", "Effective_Date", "Amount_Type_Code", "Earning_Begin_Date", "Earning_End_Date", "Policy_Coverage_Detail_Identifier", "Policy_Amount", "Insurable_Object_Identifier", "Insurance_Type_Code") VALUES
    (201, 100, 1, '2026-01-01 00:00:00', 'WRITTEN', '2026-01-01 00:00:00', '2026-12-31 00:00:00', NULL, 12000.00, NULL, 'PROPERTY'),
    (202, 100, 2, '2026-02-01 00:00:00', 'WRITTEN', '2026-02-01 00:00:00', '2027-01-31 00:00:00', NULL, 9450.00, NULL, 'AUTO'),
    (203, 200, 3, '2026-03-01 00:00:00', 'WRITTEN', '2026-03-01 00:00:00', '2027-02-28 00:00:00', NULL, 15300.00, NULL, 'PROPERTY'),
    (204, 200, 3, '2026-03-01 00:00:00', 'EARNED', '2026-03-01 00:00:00', '2026-08-31 00:00:00', NULL, 7650.00, NULL, 'PROPERTY');

INSERT INTO "Premium" ("Policy_Amount_Identifier") VALUES
    (201),
    (202),
    (203),
    (204);
