// Lead → Account + Contact + Opportunity, the classic Salesforce flow, on clearly fictional demo data.
// Run: sf apex run --target-org prospector --file scripts/lead_conversion_demo.apex
// 1. A campaign the lead responded to; 2. the lead (an inbound sponsorship enquiry) as a campaign member;
// 3. conversion; 4. the new opportunity moved onto the Sponsorship record type, priced from the price book.

Campaign c;
List<Campaign> existing = [SELECT Id FROM Campaign WHERE Name = 'DEMO Founding Partners 2027' LIMIT 1];
if (existing.isEmpty()) {
    c = new Campaign(Name = 'DEMO Founding Partners 2027', Type = 'Email', Status = 'In Progress', IsActive = true,
                     StartDate = Date.today(), EndDate = Date.today().addDays(90), BudgetedCost = 15000,
                     Description = 'Founding-partner outreach for Durban Coastal Arena (fictional demo property).');
    insert c;
} else {
    c = existing[0];
}

Lead l = new Lead(FirstName = 'Sam', LastName = 'Demo (fictional)', Company = 'DEMO Nova Mobile', Title = 'Head of Sponsorship',
                  Email = 'sam.demo@example.com', LeadSource = 'Web', Industry = 'Telecommunications', Status = 'Open - Not Contacted',
                  Description = 'Inbound enquiry: interested in the founding technology partner tier.');
insert l;
insert new CampaignMember(CampaignId = c.Id, LeadId = l.Id, Status = 'Responded');

LeadStatus converted = [SELECT MasterLabel FROM LeadStatus WHERE IsConverted = true LIMIT 1];
Database.LeadConvert lc = new Database.LeadConvert();
lc.setLeadId(l.Id);
lc.setConvertedStatus(converted.MasterLabel);
lc.setOpportunityName('DEMO Nova Mobile - Durban Coastal Arena');
Database.LeadConvertResult r = Database.convertLead(lc);
System.assert(r.isSuccess(), 'conversion failed');

Id rt = Schema.SObjectType.Opportunity.getRecordTypeInfosByDeveloperName().get('Sponsorship').getRecordTypeId();
Pricebook2 std = [SELECT Id FROM Pricebook2 WHERE IsStandard = true LIMIT 1];
Opportunity o = new Opportunity(Id = r.getOpportunityId(), RecordTypeId = rt, StageName = 'Outreach', Pricebook2Id = std.Id,
                                Property__c = 'Durban Coastal Arena', Partnership_Tier__c = 'Founding Partner - Technology',
                                CampaignId = c.Id, CloseDate = Date.today().addDays(120));
update new Account(Id = r.getAccountId(), Website = 'https://www.example-nova-mobile.com', Research_Status__c = 'Approved',
                   Reviewed_By__c = 'Demo reviewer', Fit_Score__c = 4, Last_Researched__c = Date.today());
update o;
PricebookEntry e = [SELECT Id, UnitPrice FROM PricebookEntry WHERE Pricebook2Id = :std.Id AND ProductCode = 'DCA-FP-TECH' LIMIT 1];
insert new OpportunityLineItem(OpportunityId = o.Id, PricebookEntryId = e.Id, Quantity = 1, UnitPrice = e.UnitPrice);

System.debug('DEMO account=' + r.getAccountId() + ' contact=' + r.getContactId() + ' opportunity=' + r.getOpportunityId());
